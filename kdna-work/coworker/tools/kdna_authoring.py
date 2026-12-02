"""F2b-1 — Work Studio draft → native KDNA authoring contract.

The native CLI's creation input is exactly ``{manifest, payload, members}``
(see the installed ``authoring-field-reference.md``). This module is the one
place that maps a Work ``StudioDocument`` (the UI's draft shape) to that
contract, and the one service that turns the mapped document into a real
``.kdna`` through the fixed native CLI before installing it into the library.

Two rules drive the mapping:

* every field comes from a real draft field; nothing is re-labelled as an
  another author's judgment;
* when the draft states no method term, the method is encoded as ``other``
  with an explicit absence definition and the three ``other`` roles, rather
  than silently choosing a method term for the author (the authoring reference
  calls this the one substitution no downstream check can detect).

The UI is not wired to this service in F2b-1. The existing Studio save path
remains a local, labelled preview until F2b-2 connects the real create call.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from ..kdna_extract import pasted_material_snapshot
from . import kdna_native as _native
from .kdna_library import KdnaLibrary

PROFILE = "kdna.payload.judgment"
PROFILE_VERSION = "0.5.1"
MIN_LOADER_VERSION = "0.36.0"
OUTPUT_NAME = "created.kdna"
AUTHORED_NAME = "authored-input.json"

ANSWER_KINDS = {
    "determination",
    "classification",
    "evaluation",
    "status",
    "diagnosis",
    "estimate",
    "prediction",
    "applicability",
    "ranking",
    "selection",
    "adjustment",
    "interpretation",
    "stance",
    "preference",
    "guidance",
    "composite",
    "other",
}
FORM_CAPABILITY = {
    "conclusion": "asserted_answers",
    "rule": "result_forming_rules",
}

_VERSION_RE = re.compile(r"^(\d+)(?:\.(\d+))?(?:\.(\d+))?$")
_SLUG_RE = re.compile(r"[^A-Za-z0-9._-]+")


class AuthoringError(Exception):
    """A mapping or service error that is returned as a structured body."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        stage: str = "mapping",
        field: Optional[str] = None,
        detail: Optional[dict[str, Any]] = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.stage = stage
        self.field = field
        self.detail = detail or {}

    def as_dict(self) -> dict[str, Any]:
        return {
            "ok": False,
            "code": self.code,
            "error": self.message,
            "stage": self.stage,
            "field": self.field,
            "detail": self.detail,
        }


def _error(
    code: str,
    message: str,
    *,
    stage: str = "mapping",
    field: Optional[str] = None,
    detail: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    return AuthoringError(
        code, message, stage=stage, field=field, detail=detail
    ).as_dict()


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _require_text(
    value: Any,
    code: str,
    field: str,
    message: str,
) -> str:
    text = _text(value)
    if not text:
        raise AuthoringError(code, message, field=field)
    return text


def _slug(value: Any, fallback: str = "draft") -> str:
    """ASCII slug for coordinates; a short hash keeps non-ASCII ids distinct."""
    text = _text(value)
    slug = _SLUG_RE.sub("-", text).strip("-._").lower()
    if slug:
        return slug
    if text:
        digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:8]
        return f"{fallback}-{digest}"
    return fallback


def normalize_version(value: Any) -> tuple[str, Optional[str]]:
    """Return ``(x.y.z, note)``; only real numeric release coordinates work."""
    raw = _text(value)
    match = _VERSION_RE.match(raw)
    if not match:
        raise AuthoringError(
            "KDNA_AUTHORING_VERSION_INVALID",
            "draft.version must be a numeric release coordinate (for example 0.1 or 1.0.0)",
            field="draft.version",
            detail={"value": raw or None},
        )
    major, minor, patch = match.groups()
    normalized = f"{int(major)}.{int(minor or 0)}.{int(patch or 0)}"
    note = None if normalized == raw else f"version:{raw}->{normalized}"
    return normalized, note


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _normalize_timestamp(value: Optional[str]) -> str:
    """Accept the service/test override only in the CLI's UTC form."""
    if value is None:
        return _utc_now()
    text = _text(value)
    if not re.match(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$", text):
        raise AuthoringError(
            "KDNA_AUTHORING_TIME_INVALID",
            "the authoring timestamp must be UTC in YYYY-MM-DDTHH:MM:SSZ form",
            field="now",
            detail={"value": text or None},
        )
    return text


def _absence_text(language: str, key: str) -> str:
    zh = language.lower().startswith("zh")
    texts = {
        "method_name": ("未说明方法", "Method not stated"),
        "method_definition": (
            "作者在草稿中没有说明所采用的方法；以 other 编码保留这一空缺。",
            "The draft does not state a method; the other encoding preserves that absence.",
        ),
        "method_exclusion": (
            "不能替作者选择一个更具体的方法术语。",
            "A more specific method term must not be chosen for the author.",
        ),
        "method_statement": (
            "作者未在草稿中说明方法。",
            "The draft does not state the method.",
        ),
        "basis_statement": (
            "作者未在草稿中说明判断依据。",
            "The draft does not state the basis for the judgment.",
        ),
        "relation_statement": (
            "作者未在草稿中说明判断依据如何作用于结论。",
            "The draft does not state how the basis bears on the conclusion.",
        ),
        "undecided_name": ("作者尚未决定", "Author has not decided"),
        "undecided_definition": (
            "作者在草稿中没有作出决定。",
            "The draft does not state a decision.",
        ),
        "undecided_exclusion": (
            "不能替作者作出决定。",
            "A decision must not be invented for the author.",
        ),
    }
    return texts[key][0 if zh else 1]


def _other_definition(language: str) -> dict[str, str]:
    return {
        "name": _absence_text(language, "method_name"),
        "definition": _absence_text(language, "method_definition"),
        "exclusion_reason": _absence_text(language, "method_exclusion"),
    }


def _answer_other(language: str) -> dict[str, str]:
    return {
        "name": _absence_text(language, "undecided_name"),
        "definition": _absence_text(language, "undecided_definition"),
        "exclusion_reason": _absence_text(language, "undecided_exclusion"),
    }


def _validate_definition(value: Any, field: str) -> dict[str, str]:
    if not isinstance(value, dict):
        raise AuthoringError(
            "KDNA_AUTHORING_ANSWER_OTHER_REQUIRED",
            "answer_kind 'other' needs an answer_other definition",
            field=field,
        )
    out = {}
    for key in ("name", "definition", "exclusion_reason"):
        out[key] = _require_text(
            value.get(key),
            "KDNA_AUTHORING_ANSWER_OTHER_REQUIRED",
            f"{field}.{key}",
            f"answer_other.{key} must be a non-empty string",
        )
    return out


def _default_form() -> str:
    # The Studio's station choices all end in an authored judgment statement;
    # the default form is therefore a conclusion. A draft can state "rule"
    # explicitly when its judgment is a result-forming rule.
    return "conclusion"


def _default_answer_kind(form: str, choice: str) -> str:
    if choice == "uncertain":
        return "other"
    return "preference" if form == "conclusion" else "guidance"


def _method_use(
    language: str,
    judgment_id: str,
    why: str,
) -> dict[str, Any]:
    """Encode an unstated method without borrowing a more specific term.

    The draft's ``why`` is a real authored field, so it becomes the
    "判断依据" component. The method term itself and the relation are not
    stated, and are kept as explicit absence statements. Never invent a term.
    """
    term = {"term": "other"}
    basis = why or _absence_text(language, "basis_statement")
    components = [
        {
            "id": f"component:{judgment_id}:method",
            "method": term,
            "role": "方法说明",
            "material_refs": [],
            "statement": _absence_text(language, "method_statement"),
        },
        {
            "id": f"component:{judgment_id}:basis",
            "method": term,
            "role": "判断依据",
            "material_refs": [],
            "statement": basis,
        },
        {
            "id": f"component:{judgment_id}:relation",
            "method": term,
            "role": "作用关系",
            "material_refs": [],
            "statement": _absence_text(language, "relation_statement"),
        },
    ]
    return {
        "method": term,
        "other": _other_definition(language),
        "components": components,
        "bindings": [],
    }


def _result_contract(judgment_id: str) -> dict[str, Any]:
    return {
        "id": f"result-contract:{judgment_id}",
        "form": {"term": "scalar", "vocabulary": "core"},
        "shape": {"kind": "scalar", "scalar_type": "text"},
        "minimum": 1,
        "maximum": 1,
        "allowed_result_types": [{"term": "text", "vocabulary": "core"}],
    }


def _judgment(
    issue: dict[str, Any],
    *,
    index: int,
    language: str,
    choice: str,
    draft_summary: str,
    title: str,
    actor_ids: list[str],
) -> tuple[dict[str, Any], str]:
    if not isinstance(issue, dict):
        raise AuthoringError(
            "KDNA_AUTHORING_JUDGMENT_INVALID",
            "each draft issue must be an object",
            field=f"draft.issues[{index}]",
        )
    question = _require_text(
        issue.get("question"),
        "KDNA_AUTHORING_JUDGMENT_INVALID",
        f"draft.issues[{index}].question",
        "each issue needs a non-empty question",
    )
    judgment_text = _require_text(
        issue.get("judgment"),
        "KDNA_AUTHORING_JUDGMENT_INVALID",
        f"draft.issues[{index}].judgment",
        "each issue needs a non-empty judgment",
    )
    judgment_id = _text(issue.get("id")) or f"j:{index + 1}"
    if any(ord(char) < 0x20 or 0x7F <= ord(char) <= 0x9F for char in judgment_id):
        raise AuthoringError(
            "KDNA_AUTHORING_JUDGMENT_INVALID",
            "judgment ids must not contain control characters",
            field=f"draft.issues[{index}].id",
        )

    if issue.get("method_term") or issue.get("method"):
        raise AuthoringError(
            "KDNA_AUTHORING_METHOD_TERM_UNSUPPORTED",
            "F2b-1 encodes an unstated method as 'other'; a stated method term is not mapped yet",
            field=f"draft.issues[{index}].method_term",
        )

    form = _text(issue.get("form")) or _default_form()
    if form not in FORM_CAPABILITY:
        raise AuthoringError(
            "KDNA_AUTHORING_FORM_INVALID",
            "judgment form must be 'conclusion' or 'rule'",
            field=f"draft.issues[{index}].form",
            detail={"value": form},
        )

    issue_choice = _text(issue.get("choice")) or choice
    answer_kind = _text(issue.get("answer_kind")) or _default_answer_kind(
        form, issue_choice
    )
    if answer_kind not in ANSWER_KINDS:
        raise AuthoringError(
            "KDNA_AUTHORING_ANSWER_KIND_INVALID",
            "answer_kind is not in the Core AnswerKind enum",
            field=f"draft.issues[{index}].answer_kind",
            detail={"value": answer_kind},
        )

    answer_other: Optional[dict[str, str]] = None
    answer_parts: Optional[list[Any]] = None
    if answer_kind == "other":
        if "answer_other" in issue:
            answer_other = _validate_definition(
                issue.get("answer_other"),
                f"draft.issues[{index}].answer_other",
            )
        elif issue_choice == "uncertain":
            # Only the explicit "uncertain" station maps to the not-decided
            # encoding; a custom "other" judgment keeps its default answer kind.
            answer_other = _answer_other(language)
        else:
            raise AuthoringError(
                "KDNA_AUTHORING_ANSWER_OTHER_REQUIRED",
                "answer_kind 'other' needs an answer_other definition",
                field=f"draft.issues[{index}].answer_other",
            )
    elif answer_kind == "composite":
        parts = issue.get("answer_parts")
        if not isinstance(parts, list) or len(parts) < 2:
            raise AuthoringError(
                "KDNA_AUTHORING_ANSWER_PARTS_REQUIRED",
                "answer_kind 'composite' needs at least two answer_parts",
                field=f"draft.issues[{index}].answer_parts",
            )
        answer_parts = parts

    why = _text(issue.get("why"))
    conditions = _text(issue.get("conditions"))
    contract = _result_contract(judgment_id)
    contract_id = contract["id"]

    scope_statement = conditions or draft_summary or title
    subject_statement = draft_summary or title
    core_expression = {
        "kind": "authored",
        "statement": judgment_text,
        "qualification_refs": [],
    }

    judgment: dict[str, Any] = {
        "id": judgment_id,
        "focus": question,
        "subject": {"actor_ids": list(actor_ids), "statement": subject_statement},
        "scope": {"statement": scope_statement},
        "form": form,
        "answer_kind": answer_kind,
        "core_expression": core_expression,
        "result_contract": contract,
        "method": _method_use(language, judgment_id, why),
        "material_refs": [],
        "reason_refs": [],
        "parent_ref": None,
        "ports": [],
        "inputs": [],
        "content_uses": [],
        "boundaries": {"state": "none", "value": None},
        "exceptions": {"state": "none", "value": None},
        "misuse": {"state": "none", "value": None},
        "extensions": [],
    }
    if form == "conclusion":
        judgment["result"] = {
            "contract_ref": contract_id,
            "result_type": {"term": "text", "vocabulary": "core"},
            "value": {"kind": "text", "value": judgment_text},
        }
    else:
        judgment["formation_rule"] = {
            "statement": judgment_text,
            "condition_refs": [],
            "output_contract_ref": contract_id,
        }
    if answer_other is not None:
        judgment["answer_other"] = answer_other
    if answer_parts is not None:
        judgment["answer_parts"] = answer_parts
    return judgment, form


def _pasted_provenance(
    draft: dict[str, Any], issues: list[dict[str, Any]], judgments: list[dict[str, Any]], language: str,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    source = draft.get("material_source")
    linked = [i for i, issue in enumerate(issues) if "material_source_digest" in issue]
    if source is None and not linked:
        return [], []
    try:
        snapshot = pasted_material_snapshot(source)
    except ValueError as exc:
        raise AuthoringError(
            "KDNA_AUTHORING_MATERIAL_SOURCE_INVALID",
            "the confirmed pasted material source is unavailable",
            field="draft.material_source",
        ) from exc
    digest = snapshot["digest"]
    if not linked or any(issues[i]["material_source_digest"] != digest for i in linked):
        raise AuthoringError(
            "KDNA_AUTHORING_MATERIAL_SOURCE_MISMATCH",
            "the adopted judgments must refer to the exact pasted material snapshot",
            field="draft.issues",
        )
    source_id = f"source:paste:{digest.removeprefix('sha256:')}"
    identity = "粘贴材料" if language.lower().startswith("zh") else "Pasted material"
    return [
        {"id": source_id, "identity": f"{identity} · {snapshot['title']}", "digest": digest},
    ], [
        {"id": f"source-use:paste:{index + 1}", "role": "support", "source_ref": source_id,
         "target_kind": "judgment", "target_ref": judgments[index]["id"]}
        for index in linked
    ]


_REPLACEMENT_DECLARER = {"id": "actor:work:limit-declarer", "kind": "anonymous"}


def _replacement_records(judgment_id: str, values: dict[str, str]) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    key = hashlib.sha256(judgment_id.encode("utf-8")).hexdigest()
    boundary_id = f"boundary:work:limit:{key}"
    exception_id = f"exception:work:limit:{key}"
    condition_id = f"condition:work:limit:{key}"
    applies_to = {"kind": "judgments", "judgment_refs": [judgment_id]}
    boundary = {
        "id": boundary_id, "effect": "limit", "statement": values["limit"],
        "declared_by": _REPLACEMENT_DECLARER["id"], "applies_to": applies_to, "exception_refs": [exception_id],
    }
    replacement = {
        **boundary, "id": f"{boundary_id}:replacement", "statement": values["replacement"],
        "exception_refs": [],
    }
    declared = {
        "id": exception_id, "statement": replacement["statement"], "boundary_ref": boundary_id,
        "when": {"kind": "condition", "id": condition_id}, "applies_to": applies_to,
        "effect": {"kind": "replace_limit", "replacement": replacement},
    }
    condition = {
        "id": condition_id, "owner_ref": {"kind": "exception", "id": exception_id},
        "expression": {"kind": "interpreted", "statement": values["trigger"]},
    }
    return boundary, declared, condition


def _declared_record(judgment: dict[str, Any], key: str, record_id: str) -> dict[str, Any] | None:
    declaration = judgment.get(key) or {}
    if declaration.get("state") == "provided":
        return next((value for value in declaration["value"] if value.get("id") == record_id), None)
    return None


def _apply_replacement_limit(
    payload: dict[str, Any], judgment: dict[str, Any], issue: dict[str, Any], *, index: int, amending: bool = False,
) -> bool:
    """Apply an explicitly confirmed limit without rewriting other saved declarations."""
    if "replacement_limit" not in issue:
        return False
    field = f"draft.issues[{index}].replacement_limit"
    confirmed = issue["replacement_limit"]
    fields = {"trigger", "limit", "replacement"}
    if (not isinstance(confirmed, dict) or set(confirmed) != fields
            or any(not _text(confirmed[key]) for key in fields)
            or not _text(issue.get("conditions")) or "boundaries" in issue or "exceptions" in issue):
        raise AuthoringError(
            "KDNA_AUTHORING_REPLACEMENT_LIMIT_INVALID",
            "a replacement requires a reviewed scope, trigger, original limit and replacement limit",
            field=field,
        )
    judgment_id = judgment["id"]
    digest = _text(issue.get("material_source_digest"))
    matching_sources = {source["id"] for source in payload.get("sources", []) if source.get("digest") == digest}
    if judgment.get("form") != "rule" or not digest or not any(
        use.get("target_kind") == "judgment" and use.get("target_ref") == judgment_id
        and use.get("source_ref") in matching_sources
        for use in payload.get("source_uses", [])
    ):
        raise AuthoringError(
            "KDNA_AUTHORING_REPLACEMENT_LIMIT_SOURCE_REQUIRED",
            "the replacement limit needs a rule linked to its original pasted material",
            field=field,
        )
    values = {key: _text(confirmed[key]) for key in fields}
    boundary, declared, condition = _replacement_records(judgment_id, values)
    conditions = payload.setdefault("conditions", [])
    actors = payload.setdefault("actors", [])
    prior_actor = next((entry for entry in actors if entry.get("id") == _REPLACEMENT_DECLARER["id"]), None)
    prior_condition = next((entry for entry in conditions if entry.get("id") == condition["id"]), None)
    prior_boundary = _declared_record(judgment, "boundaries", boundary["id"])
    prior_exception = _declared_record(judgment, "exceptions", declared["id"])
    if prior_actor == _REPLACEMENT_DECLARER and prior_boundary and prior_exception and prior_condition:
        original_replacement = (prior_exception.get("effect") or {}).get("replacement") or {}
        original_values = {
            "limit": _text(prior_boundary.get("statement")),
            "replacement": _text(original_replacement.get("statement")),
            "trigger": _text((prior_condition.get("expression") or {}).get("statement")),
        }
        if (all(original_values.values())
                and (prior_boundary, prior_exception, prior_condition) == _replacement_records(judgment_id, original_values)):
            if original_values == values:
                return False
            if amending:
                prior_boundary["statement"] = values["limit"]
                prior_exception["statement"] = original_replacement["statement"] = values["replacement"]
                prior_condition["expression"]["statement"] = values["trigger"]
                return True

    unprovided = ({"state": "none", "value": None}, {"state": "unknown", "value": None})
    if (amending or judgment.get("boundaries") not in unprovided or judgment.get("exceptions") not in unprovided
            or prior_condition is not None or prior_actor not in (None, _REPLACEMENT_DECLARER)):
        raise AuthoringError(
            "KDNA_AUTHORING_REPLACEMENT_LIMIT_CONFLICT",
            "the saved replacement must be explicitly amended and match the Work declaration",
            field=field,
        )
    if prior_actor is None:
        actors.append(dict(_REPLACEMENT_DECLARER))
    conditions.append(condition)
    judgment["boundaries"] = {"state": "provided", "value": [boundary]}
    judgment["exceptions"] = {"state": "provided", "value": [declared]}
    return True


def authoring_from_draft(
    draft: dict[str, Any],
    *,
    language: Optional[str],
    asset_id: Optional[str] = None,
    author_name: Optional[str] = None,
    members: Optional[list[dict[str, Any]]] = None,
    choice: Optional[str] = None,
    now: Optional[str] = None,
    allow_material_exceptions: bool = False,
) -> dict[str, Any]:
    """Map one Studio draft to ``{manifest, payload, members}``.

    Returns ``{"authored": ..., "mapping": ...}``. The mapping notes are part
    of the response so the API can show which defaults were applied and which
    draft fields were deliberately not mapped (free-text source notes, local
    domain labels, attachments).
    """
    if not isinstance(draft, dict):
        raise AuthoringError(
            "KDNA_AUTHORING_DRAFT_INVALID",
            "draft must be an object",
            field="draft",
        )
    lang = _require_text(
        language,
        "KDNA_AUTHORING_LANGUAGE_REQUIRED",
        "language",
        "language must be explicit (for example zh or en)",
    )
    title = _require_text(
        draft.get("title"),
        "KDNA_AUTHORING_TITLE_REQUIRED",
        "draft.title",
        "draft.title must be non-empty",
    )
    summary = _text(draft.get("summary"))
    draft_id = _text(draft.get("id")) or "draft"
    relation = _text(draft.get("relation")) or "mine"
    if relation not in ("mine", "research"):
        code = (
            "KDNA_AUTHORING_RELATION_COLLECTED"
            if relation == "collected"
            else "KDNA_AUTHORING_RELATION_UNSUPPORTED"
        )
        raise AuthoringError(
            code,
            "only the Work author's own or research judgments are authored here",
            field="draft.relation",
            detail={"value": relation},
        )

    version, version_note = normalize_version(draft.get("version"))
    issues = draft.get("issues")
    if not isinstance(issues, list) or not issues:
        raise AuthoringError(
            "KDNA_AUTHORING_JUDGMENT_REQUIRED",
            "draft.issues must contain at least one judgment",
            field="draft.issues",
        )

    slug = _slug(draft_id)
    requested_asset_id = _text(asset_id)
    if requested_asset_id:
        resolved_asset_id = requested_asset_id
        uid_slug = _slug(
            requested_asset_id[len("asset:") :]
            if requested_asset_id.startswith("asset:")
            else requested_asset_id
        )
    else:
        resolved_asset_id = f"asset:work:{slug}"
        uid_slug = slug
    asset_uid = f"uid:work:{uid_slug}"

    actor_name = _text(author_name)
    actor_id = f"actor:work:{_slug(actor_name, 'author')}" if actor_name else ""
    creator = {"id": actor_id, "kind": "person", "name": actor_name} if actor_name else None
    actors = [creator] if creator else []
    # The Studio has no subject-actor field. The author is declared as the
    # creator/actor, but is not silently asserted to be the judgment's subject.
    subject_actor_ids: list[str] = []

    choice_text = _text(choice) or _text(draft.get("choice"))
    answer_kind_defaulted = any(
        isinstance(issue, dict) and not _text(issue.get("answer_kind"))
        for issue in issues
    )
    form_defaulted = any(
        isinstance(issue, dict) and not _text(issue.get("form"))
        for issue in issues
    )
    judgments: list[dict[str, Any]] = []
    forms: list[str] = []
    seen_ids: set[str] = set()
    for index, issue in enumerate(issues):
        judgment, form = _judgment(
            issue,
            index=index,
            language=lang,
            choice=choice_text,
            draft_summary=summary,
            title=title,
            actor_ids=subject_actor_ids,
        )
        if judgment["id"] in seen_ids:
            raise AuthoringError(
                "KDNA_AUTHORING_JUDGMENT_ID_DUPLICATE",
                "draft issue ids must be unique",
                field=f"draft.issues[{index}].id",
                detail={"id": judgment["id"]},
            )
        seen_ids.add(judgment["id"])
        judgments.append(judgment)
        forms.append(form)

    sources, source_uses = _pasted_provenance(draft, issues, judgments, lang)
    if all(form == "conclusion" for form in forms):
        capability = "asserted_answers"
    elif all(form == "rule" for form in forms):
        capability = "result_forming_rules"
    else:
        capability = "mixed"

    if members is None:
        member_list: list[dict[str, Any]] = []
    elif isinstance(members, list) and all(isinstance(item, dict) for item in members):
        try:
            member_list = json.loads(json.dumps(members, ensure_ascii=False))
        except (TypeError, ValueError) as exc:
            raise AuthoringError(
                "KDNA_AUTHORING_MEMBERS_INVALID",
                "members must be JSON attachment descriptors",
                field="members",
                detail={"error": str(exc)},
            ) from exc
    else:
        raise AuthoringError(
            "KDNA_AUTHORING_MEMBERS_INVALID",
            "members must be an array of attachment descriptors",
            field="members",
        )

    first_question = judgments[0]["focus"]
    summary_text = summary or title
    timestamp = _normalize_timestamp(now)
    domain_note = _text(draft.get("domain"))
    asset_type = "sample" if draft.get("example") is True else "domain"

    manifest = {
        "asset_id": resolved_asset_id,
        "asset_uid": asset_uid,
        "asset_type": asset_type,
        "title": title,
        "version": version,
        "judgment_version": version,
        "created_at": timestamp,
        "updated_at": timestamp,
        "compatibility": {
            "min_loader_version": MIN_LOADER_VERSION,
            "profile": PROFILE,
            "profile_version": PROFILE_VERSION,
        },
        "runtime": {"mandatory_entries": []},
        "summary": summary_text,
        "languages": [lang],
        "lineage": [],
        "history": {
            "coverage": "complete",
            "statement": f"Initial authored asset created from Work Studio draft {draft_id}.",
            "entries": [],
        },
    }
    if creator:
        manifest["creator"] = creator
    payload = {
        "profile": PROFILE,
        "profile_version": PROFILE_VERSION,
        "asset": {
            "asset_id": resolved_asset_id,
            "asset_version": version,
            "judgment_version": version,
        },
        "actors": actors,
        "scope": {"statement": summary_text},
        "declarations": {
            "highest_question": {"state": "provided", "value": first_question},
            "boundaries": {"state": "none", "value": None},
        },
        "kernel": {"purpose": {"kind": "summary"}, "foundation_refs": []},
        "contracts": [],
        "conditions": [],
        "shared_declarations": [],
        "materials": [],
        "reasons": [],
        "sources": sources,
        "source_uses": source_uses,
        "resources": [],
        "relationships": [],
        "dependencies": [],
        "examples": [],
        "exceptions": [],
        "misuse": [],
        "reading_order": [judgment["id"] for judgment in judgments],
        "extensions": [],
        "judgments": judgments,
        "asset_capability": capability,
    }
    if allow_material_exceptions:
        for index, (issue, judgment) in enumerate(zip(issues, judgments)):
            if issue.get("material_source_digest"):
                # Extracted scope is prose and carries no formal exception declaration.
                judgment["exceptions"] = {"state": "unknown", "value": None}
            _apply_replacement_limit(payload, judgment, issue, index=index)
    authored = {"manifest": manifest, "payload": payload, "members": member_list}

    notes = [
        f"asset_type:{asset_type}",
        f"relation:{relation}",
        "method:other (absence encoding; no method term was stated)",
        f"answer_kind:{','.join(sorted({j['answer_kind'] for j in judgments}))}",
        "highest_question:first issue question (the draft has no explicit highest-question field)",
        f"author:{actor_id}" if actor_id else "author:none",
        f"members:{len(member_list)}",
        "source_note:issue.source is free text and is not mapped to structured KDNA sources",
        "domain_note:Studio domain labels are not mapped to KDNA domain declarations",
    ]
    if source_uses:
        notes.append(f"pasted_material_source:{len(source_uses)} judgment references")
    if answer_kind_defaulted:
        notes.append(
            "answer_kind_defaults:conclusion=preference,rule=guidance"
        )
    if form_defaulted:
        notes.append("form_default:conclusion (the draft has no form field)")
    if version_note:
        notes.append(version_note)
    if domain_note:
        notes.append(f"studio_domain:{domain_note}")

    return {
        "authored": authored,
        "mapping": {
            "draft_id": draft_id,
            "asset_id": resolved_asset_id,
            "asset_uid": asset_uid,
            "version": version,
            "asset_type": asset_type,
            "asset_capability": capability,
            "judgment_ids": [judgment["id"] for judgment in judgments],
            "notes": notes,
        },
    }


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _unlink(path: Path) -> None:
    try:
        path.unlink()
    except FileNotFoundError:
        pass


def _write_private(path: Path, data: dict[str, Any]) -> None:
    # The directory is private, but create the file itself with 0600 from the
    # first byte rather than relying on a later chmod.
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(json.dumps(data, ensure_ascii=False, indent=2))
    os.chmod(path, 0o600)


def _create_evidence(created: dict[str, Any]) -> dict[str, Any]:
    """Keep the creation proof, not the CLI's temporary output path."""
    result = created.get("result") or {}
    if not isinstance(result, dict):
        result = {}
    evidence = result.get("evidence") or {}
    if not isinstance(evidence, dict):
        evidence = {}
    output_evidence = evidence.get("output") or {}
    if not isinstance(output_evidence, dict):
        output_evidence = {}
    return {
        "status": created.get("status"),
        "contract": evidence.get("contract"),
        "request_digest": evidence.get("request_digest"),
        "input_digest": evidence.get("input_digest"),
        "input": evidence.get("input"),
        "output": {
            key: output_evidence.get(key)
            for key in ("A", "C", "E")
            if key in output_evidence
        },
        "output_ir_digest": evidence.get("output_ir_digest"),
        "payload_preservation": evidence.get("payload_preservation"),
        "proof": evidence.get("proof"),
        "output_delivery": evidence.get("output_delivery"),
        "states": result.get("states"),
        "action_authorized": result.get("action_authorized"),
        "creation_accepted": result.get("creation_accepted"),
        "adoption": result.get("adoption"),
    }


def create_authored(
    authored: dict[str, Any],
    *,
    library: Optional[KdnaLibrary] = None,
    source: str = "work-authoring",
    work_dir: Optional[str | Path] = None,
    mapping: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """Create one ``.kdna`` through the fixed native CLI, then install it.

    ``work_dir`` exists for controlled tests only: production callers get a
    private temporary directory that is removed on return. The output file is
    never overwritten; an existing ``created.kdna`` blocks before the CLI runs.
    Any failure after creation removes the output and leaves the library index
    untouched.
    """
    if (
        not isinstance(authored, dict)
        or not isinstance(authored.get("manifest"), dict)
        or not isinstance(authored.get("payload"), dict)
        or not isinstance(authored.get("members"), list)
        or set(authored) != {"manifest", "payload", "members"}
    ):
        return _error(
            "KDNA_AUTHORING_AUTHORED_INVALID",
            "authored input must contain exactly manifest, payload and members",
            field="authored",
        )

    lib = library or KdnaLibrary()
    temp_context: Optional[tempfile.TemporaryDirectory[str]] = None
    try:
        if work_dir is None:
            temp_context = tempfile.TemporaryDirectory(prefix="kdna-work-authoring-")
            base = Path(temp_context.name)
            retained = False
        else:
            base = Path(work_dir).expanduser()
            base.mkdir(parents=True, exist_ok=True)
            retained = True
        authored_path = base / AUTHORED_NAME
        output_path = base / OUTPUT_NAME
        if output_path.exists():
            return _error(
                "KDNA_AUTHORING_OUTPUT_EXISTS",
                "the create target already exists; authoring never overwrites",
                stage="create",
                field="output",
                detail={"name": OUTPUT_NAME},
            )

        try:
            _write_private(authored_path, authored)
            created = _native.create(str(authored_path), str(output_path))
        except _native.KdnaNativeError as exc:
            _unlink(output_path)
            return _error(
                "KDNA_AUTHORING_CREATE_FAILED",
                "native create could not run",
                stage="create",
                detail={"create": exc.as_dict(), "mapping": mapping},
            )
        except Exception as exc:  # noqa: BLE001 - a write/launch failure is a create failure
            _unlink(output_path)
            return _error(
                "KDNA_AUTHORING_CREATE_FAILED",
                "native create failed before producing an asset",
                stage="create",
                detail={"error": str(exc), "mapping": mapping},
            )
        if not created.get("ok"):
            _unlink(output_path)
            return _error(
                "KDNA_AUTHORING_CREATE_FAILED",
                "native create rejected the authored document",
                stage="create",
                detail={"create": created, "mapping": mapping},
            )

        if not output_path.is_file():
            _unlink(output_path)
            return _error(
                "KDNA_AUTHORING_CREATE_FAILED",
                "native create reported success without an output file",
                stage="create",
                detail={"create": created, "mapping": mapping},
            )
        digest = _sha256(output_path)
        result = created.get("result") or {}
        output = result.get("output") if isinstance(result, dict) else None
        evidence = result.get("evidence") if isinstance(result, dict) else None
        evidence_output = (
            evidence.get("output") if isinstance(evidence, dict) else None
        )
        expected_hex = output.get("sha256") if isinstance(output, dict) else None
        if expected_hex and expected_hex != digest:
            _unlink(output_path)
            return _error(
                "KDNA_AUTHORING_OUTPUT_MISMATCH",
                "the created file does not match the create output digest",
                stage="create",
                detail={
                    "expected": expected_hex,
                    "actual": digest,
                    "mapping": mapping,
                },
            )
        expected_a = (
            evidence_output.get("A")
            if isinstance(evidence_output, dict)
            else None
        )
        if expected_a and expected_a != f"sha256:{digest}":
            _unlink(output_path)
            return _error(
                "KDNA_AUTHORING_OUTPUT_MISMATCH",
                "the created file does not match the creation evidence digest A",
                stage="create",
                detail={
                    "expected": expected_a,
                    "actual": f"sha256:{digest}",
                    "mapping": mapping,
                },
            )

        try:
            installed = lib.install(str(output_path), source=source, validator="native")
        except Exception as exc:  # noqa: BLE001 - any install exception is a failure
            _unlink(output_path)
            return _error(
                "KDNA_AUTHORING_INSTALL_FAILED",
                "the created asset could not be installed into the library",
                stage="install",
                detail={
                    "error": str(exc),
                    "create": _create_evidence(created),
                    "mapping": mapping,
                },
            )
        if not installed.get("ok"):
            _unlink(output_path)
            return _error(
                "KDNA_AUTHORING_INSTALL_FAILED",
                "the library rejected the created asset",
                stage="install",
                detail={
                    "install": installed,
                    "create": _create_evidence(created),
                    "mapping": mapping,
                },
            )

        entry = installed.get("entry") or {}
        expected_asset = f"sha256:{digest}"
        manifest = authored.get("manifest") or {}
        created_asset_id = _text(manifest.get("asset_id"))
        created_version = _text(manifest.get("version"))
        if (
            entry.get("asset_sha256") != expected_asset
            or entry.get("asset_id") != created_asset_id
            or entry.get("version") != created_version
        ):
            # The library claims success but its entry does not describe the
            # file we just created. Never leave that entry behind: remove the
            # exact created coordinate, and if the rollback itself fails,
            # expose the remaining entry explicitly as installed_partial.
            _unlink(output_path)
            if created_asset_id and created_version:
                try:
                    rollback = lib.uninstall(created_asset_id, version=created_version)
                except Exception as exc:  # noqa: BLE001 - surfaced below
                    rollback = {"ok": False, "error": str(exc)}
            else:
                rollback = {
                    "ok": False,
                    "error": "the created asset coordinate is missing from the manifest",
                }
            detail = {
                "entry_sha256": entry.get("asset_sha256"),
                "created_sha256": expected_asset,
                "entry_asset_id": entry.get("asset_id"),
                "entry_version": entry.get("version"),
                "created_asset_id": created_asset_id,
                "created_version": created_version,
                "rollback": rollback,
                "mapping": mapping,
            }
            if not rollback.get("ok"):
                return {
                    "ok": False,
                    "code": "KDNA_AUTHORING_INSTALL_PARTIAL",
                    "error": (
                        "the library reported a mismatched entry and the target "
                        "version could not be rolled back"
                    ),
                    "stage": "install",
                    "installed_partial": True,
                    "entry": entry,
                    "rollback": rollback,
                    "detail": detail,
                }
            return {
                "ok": False,
                "code": "KDNA_AUTHORING_INSTALL_MISMATCH",
                "error": (
                    "the library entry did not match the created file; the "
                    "target version was rolled back"
                ),
                "stage": "install",
                "installed_partial": False,
                "rollback": rollback,
                "detail": detail,
            }
        if not isinstance(result, dict):
            result = {}
        bytes_out = output.get("bytes") if isinstance(output, dict) else None
        return {
            "ok": True,
            "asset_id": entry.get("asset_id") or result.get("asset_id"),
            "version": entry.get("version"),
            "entry": entry,
            "library_root": str(lib.root),
            "file": entry.get("file"),
            "already_present": installed.get("already_present", False),
            "created": {
                "status": created.get("status"),
                "bytes": bytes_out if bytes_out is not None else output_path.stat().st_size,
                "sha256": digest,
                "evidence": _create_evidence(created),
                "retained": retained,
                **({"work_file": str(output_path)} if retained else {}),
            },
            "mapping": mapping,
        }
    finally:
        if temp_context is not None:
            temp_context.cleanup()


def create_from_draft(
    draft: dict[str, Any],
    *,
    language: Optional[str],
    library: Optional[KdnaLibrary] = None,
    asset_id: Optional[str] = None,
    author_name: Optional[str] = None,
    members: Optional[list[dict[str, Any]]] = None,
    choice: Optional[str] = None,
    now: Optional[str] = None,
    work_dir: Optional[str | Path] = None,
) -> dict[str, Any]:
    """Map a Studio draft and create + install it, returning one structured body."""
    try:
        mapped = authoring_from_draft(
            draft,
            language=language,
            asset_id=asset_id,
            author_name=author_name,
            members=members,
            choice=choice,
            now=now,
            allow_material_exceptions=True,
        )
    except AuthoringError as exc:
        return exc.as_dict()
    except Exception as exc:  # noqa: BLE001 - keep the API response structured
        return _error(
            "KDNA_AUTHORING_MAPPING_FAILED",
            "the draft could not be mapped to the authoring contract",
            detail={"error": str(exc), "type": type(exc).__name__},
        )
    return create_authored(
        mapped["authored"],
        library=library,
        mapping=mapped["mapping"],
        work_dir=work_dir,
    )
