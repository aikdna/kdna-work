"""Work Studio draft & ``kdna.draft/1`` -> native Container 0.6.0 authoring contract.

Supports two aligned creation paths backed strictly by ``@aikdna/kdna-cli@0.47.5``:

1. Direct ``kdna.draft/1`` compilation and creation via ``kdna create --draft``
   (``build_kdna_draft``, ``compile_kdna_draft``, ``create_from_kdna_draft``).
2. Work ``StudioDocument`` mapping to ``{manifest, payload, members}``
   (``authoring_from_draft``, ``create_authored``, ``create_from_draft``) with
   lossless support for ``method`` (all 16 canonical Core terms + explicit
   ``other`` absence encoding), ``boundaries``, ``exceptions``, ``misuse``,
   ``keywords``, ``domain``, ``sections`` (``kdna.reading-sections/1``),
   ``relationships``, ``sources`` / ``source_refs``, ``reasons``, ``example``,
   ``worldview``, ``value_order``, and ``lineage``.

Protocol Neutrality invariant:
* ``asset_type`` is strictly constrained to the official Core enum
  ``{"domain", "cluster", "tool", "sample", "fixture", "bundle"}``.
* When a draft states no method term, ``other`` absence encoding is preserved
  instead of guessing a method term for the author.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional

from . import kdna_native as _native
from .kdna_library import (
    PROTECTED_NEUTRAL_SUMMARY,
    PROTECTED_NEUTRAL_TITLE,
    KdnaLibrary,
)

PROFILE = "kdna.payload.judgment"
PROFILE_VERSION = "0.5.1"
MIN_LOADER_VERSION = _native.CORE_VERSION
DRAFT_FORMAT = "kdna.draft/1"
OUTPUT_NAME = "created.kdna"
AUTHORED_NAME = "authored-input.json"
DRAFT_NAME = "draft-input.json"

ASSET_TYPES = frozenset({
    "domain",
    "cluster",
    "tool",
    "sample",
    "fixture",
    "bundle",
})

BOUNDARY_EFFECTS = frozenset({"exclude", "limit", "out_of_domain"})
UNPROVIDED_DECLARATION_STATES = frozenset({"none", "unknown", "not_applicable"})
REASON_ROLES = frozenset({"support", "counter", "qualification", "calibration"})

PASTED_MATERIAL_SOURCE = "paste"
_MAX_PASTED_MATERIAL_CHARS = 4000


def pasted_material_snapshot(material: Any) -> dict[str, str]:
    """Describe the exact normalized pasted text sent for extraction."""
    if not isinstance(material, dict):
        raise ValueError("invalid_pasted_material")
    title = material.get("title")
    content = material.get("content")
    if not isinstance(title, str) or not isinstance(content, str):
        raise ValueError("invalid_pasted_material")
    title, content = title.strip(), content.strip()
    if not title or len(title) > 200 or not content:
        raise ValueError("invalid_pasted_material")
    if len(content) > _MAX_PASTED_MATERIAL_CHARS:
        raise ValueError("material_too_long")
    return {
        "source": PASTED_MATERIAL_SOURCE,
        "title": title,
        "content": content,
        "digest": "sha256:" + hashlib.sha256(content.encode("utf-8")).hexdigest(),
    }
ACTOR_KINDS = frozenset({
    "person",
    "organization",
    "collective",
    "anonymous",
    "asset_native",
    "agent",
})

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

# Official 16-term method role table aligned with @aikdna/kdna-cli@0.47.5
# (docs/authoring-field-reference.md §6). Each entry is (required_roles, optional_roles).
METHOD_ROLES: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    "analogy": (
        ("reference_case", "correspondence", "transfer_rule"),
        ("key_differences", "non_transferable_limits"),
    ),
    "calculation": (
        ("inputs_and_meaning", "formula_or_relation"),
        ("assumptions", "bounds", "error_notes"),
    ),
    "causal_analysis": (
        ("phenomenon", "causal_link"),
        ("candidate_causes", "distinguishing_basis", "counterfactual_cases"),
    ),
    "criteria_comparison": (
        ("criterion", "comparison_method", "decision_rule"),
        ("baseline_floor", "exceptions"),
    ),
    "elimination": (
        ("candidate_set", "elimination_criteria", "retention_rule"),
        ("special_cases",),
    ),
    "evidence_analysis": (
        ("materials_used", "evidence_link"),
        ("contrary_evidence", "weighing_rationale"),
    ),
    "experience": (
        ("lesson",),
        ("reference_experience", "applicable_cases", "exceptions"),
    ),
    "feedback": (
        ("target", "signal", "adjustment_rule"),
        ("stop_condition", "conflict_handling"),
    ),
    "feeling": (
        ("personal_preference",),
        ("experience_notes", "preference_shift"),
    ),
    "inference": (
        ("premise", "derivation"),
        ("key_assumptions", "exceptions"),
    ),
    "interpretation": (
        ("subject_interpreted", "interpretive_link"),
        ("context", "cues", "alternative_readings"),
    ),
    "observation": (
        ("observed_basis",),
        ("criteria", "observation_limits"),
    ),
    "other": (
        ("method_description", "basis", "relation"),
        ("notes", "limits"),
    ),
    "recognition": (
        ("features", "category_definition", "matching_rule"),
        ("confusable_cases",),
    ),
    "simulation": (
        ("initial_conditions", "change_assumptions", "progression"),
        ("branching_scenarios", "inflection_signals"),
    ),
    "tradeoff": (
        ("options", "factors", "priority_rule"),
        ("accepted_cost", "priority_shift"),
    ),
}

# Legacy Chinese aliases accepted for "other" role keys.
_OTHER_ROLE_ALIASES = {
    "方法说明": "method_description",
    "判断依据": "basis",
    "作用关系": "relation",
    "补充说明": "notes",
    "限制": "limits",
}

# Normative relationship tuples from authoring-field-reference.md §9.
RELATIONSHIP_TUPLES: dict[str, dict[str, str]] = {
    "support": {
        "direction": "directed",
        "from_role": "supporter",
        "to_role": "claim",
        "operator": "supports",
        "effect": "offers_support",
    },
    "complement": {
        "direction": "directed",
        "from_role": "supplement",
        "to_role": "base",
        "operator": "complements",
        "effect": "adds_perspective",
    },
    "qualify": {
        "direction": "directed",
        "from_role": "qualifier",
        "to_role": "qualified",
        "operator": "qualifies",
        "effect": "limits_interpretation",
    },
    "conflict": {
        "direction": "undirected",
        "from_role": "side_a",
        "to_role": "side_b",
        "operator": "conflicts_with",
        "effect": "preserves_disagreement",
    },
}

_VERSION_RE = re.compile(r"^(\d+)(?:\.(\d+))?(?:\.(\d+))?$")
_SLUG_RE = re.compile(r"[^A-Za-z0-9._-]+")
_DRAFT_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9._-]*$")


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
        "feeling_default": (
            "作者的个人直觉与审美偏好。",
            "Author's personal feeling and aesthetic preference.",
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


def _validate_definition(value: Any, field: str, code: str = "KDNA_AUTHORING_ANSWER_OTHER_REQUIRED") -> dict[str, str]:
    if not isinstance(value, dict):
        raise AuthoringError(
            code,
            f"{field} must be an object with name, definition, and exclusion_reason",
            field=field,
        )
    out = {}
    for key in ("name", "definition", "exclusion_reason"):
        out[key] = _require_text(
            value.get(key),
            code,
            f"{field}.{key}",
            f"{field}.{key} must be a non-empty string",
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


def _compile_method(
    issue: dict[str, Any],
    *,
    index: int,
    language: str,
    judgment_id: str,
    why: str,
) -> tuple[dict[str, Any], str]:
    """Compile a stated or unstated method into the Core 0.6.0 MethodUse shape.

    Returns ``(method_obj, method_term)``.
    """
    raw_method = issue.get("method")
    raw_term = issue.get("method_term")
    raw_roles = issue.get("method_roles")
    field = f"draft.issues[{index}].method"

    if raw_method is None and not _text(raw_term):
        return _method_use(language, judgment_id, why), "other"

    # Full Core MethodUse object pass-through (validated against official table).
    if (
        isinstance(raw_method, dict)
        and isinstance(raw_method.get("method"), dict)
        and isinstance(raw_method.get("components"), list)
    ):
        term = _text(raw_method["method"].get("term"))
        if term not in METHOD_ROLES:
            raise AuthoringError(
                "KDNA_AUTHORING_METHOD_INVALID",
                f"unknown method term {term!r}; expected one of {sorted(METHOD_ROLES)}",
                field=field,
                detail={"term": term},
            )
        if not raw_method["components"]:
            raise AuthoringError(
                "KDNA_AUTHORING_METHOD_ROLES_INVALID",
                f"method '{term}' requires non-empty components",
                field=f"{field}.components",
            )
        copied = json.loads(json.dumps(raw_method, ensure_ascii=False))
        copied.setdefault("bindings", [])
        if term == "other" and "other" not in copied:
            copied["other"] = _other_definition(language)
        return copied, term

    # Friendly shape: string term, method_term + method_roles, or {term, roles, other?}
    other_spec = None
    roles_input: dict[str, Any] = {}
    if isinstance(raw_method, dict):
        term = _text(raw_method.get("term")) or _text(raw_term)
        if raw_method.get("roles") is not None:
            if not isinstance(raw_method.get("roles"), dict):
                raise AuthoringError(
                    "KDNA_AUTHORING_METHOD_ROLES_INVALID",
                    "method.roles must be an object mapping role names to text",
                    field=f"{field}.roles",
                )
            roles_input = dict(raw_method["roles"])
        other_spec = raw_method.get("other")
    elif isinstance(raw_method, str):
        term = _text(raw_method)
        if isinstance(raw_roles, dict):
            roles_input = dict(raw_roles)
    else:
        term = _text(raw_term)
        if isinstance(raw_roles, dict):
            roles_input = dict(raw_roles)

    if not term:
        return _method_use(language, judgment_id, why), "other"
    if term not in METHOD_ROLES:
        raise AuthoringError(
            "KDNA_AUTHORING_METHOD_INVALID",
            f"unknown method term {term!r}; expected one of {sorted(METHOD_ROLES)}",
            field=field,
            detail={"term": term, "allowed": sorted(METHOD_ROLES)},
        )

    required_roles, optional_roles = METHOD_ROLES[term]
    allowed_roles = set(required_roles) | set(optional_roles)

    # Explicit "other" with no custom roles preserves absence encoding.
    if term == "other" and not roles_input and other_spec is None:
        return _method_use(language, judgment_id, why), "other"

    normalized_roles: dict[str, str] = {}
    for raw_k, raw_v in roles_input.items():
        if not isinstance(raw_k, str) or not raw_k.strip():
            continue
        role_key = _OTHER_ROLE_ALIASES.get(raw_k.strip(), raw_k.strip()) if term == "other" else raw_k.strip()
        if role_key not in allowed_roles:
            raise AuthoringError(
                "KDNA_AUTHORING_METHOD_ROLES_INVALID",
                f"role {raw_k!r} is not valid for method '{term}'; allowed roles: {sorted(allowed_roles)}",
                field=f"{field}.roles.{raw_k}",
                detail={"term": term, "role": raw_k, "allowed": list(required_roles + optional_roles)},
            )
        val = _text(raw_v)
        if val:
            normalized_roles[role_key] = val

    # Convenience defaults for single-required-role terms (matching kdna.draft/1).
    if not normalized_roles:
        if term == "feeling":
            normalized_roles["personal_preference"] = why or _absence_text(language, "feeling_default")
        elif term == "observation" and why:
            normalized_roles["observed_basis"] = why
        elif term == "experience" and why:
            normalized_roles["lesson"] = why
        elif term == "other":
            normalized_roles = {
                "method_description": _absence_text(language, "method_statement"),
                "basis": why or _absence_text(language, "basis_statement"),
                "relation": _absence_text(language, "relation_statement"),
            }

    missing_roles = [r for r in required_roles if not normalized_roles.get(r)]
    if missing_roles:
        raise AuthoringError(
            "KDNA_AUTHORING_METHOD_ROLES_INVALID",
            f"method '{term}' requires non-empty role(s): {', '.join(missing_roles)}",
            field=f"{field}.roles",
            detail={"term": term, "missing_roles": missing_roles, "required_roles": list(required_roles)},
        )

    ordered_roles = [r for r in (*required_roles, *optional_roles) if normalized_roles.get(r)]
    term_ref = {"term": term}
    components = [
        {
            "id": f"component:{judgment_id}:{role}",
            "method": term_ref,
            "role": role,
            "material_refs": [],
            "statement": normalized_roles[role],
        }
        for role in ordered_roles
    ]
    out: dict[str, Any] = {
        "method": term_ref,
        "components": components,
        "bindings": [],
    }
    if term == "other":
        if other_spec is not None:
            out["other"] = _validate_definition(
                other_spec, f"{field}.other", code="KDNA_AUTHORING_METHOD_INVALID"
            )
        else:
            out["other"] = _other_definition(language)
    return out, term


def _result_contract(judgment_id: str) -> dict[str, Any]:
    return {
        "id": f"result-contract:{judgment_id}",
        "form": {"term": "scalar", "vocabulary": "core"},
        "shape": {"kind": "scalar", "scalar_type": "text"},
        "minimum": 1,
        "maximum": 1,
        "allowed_result_types": [{"term": "text", "vocabulary": "core"}],
    }


def _is_core_declaration(value: Any) -> bool:
    return (
        isinstance(value, dict)
        and isinstance(value.get("state"), str)
        and "value" in value
        and set(value) <= {"state", "value"}
    )


def _compile_boundaries(
    raw: Any,
    *,
    field: str,
    id_prefix: str,
    applies_to: dict[str, Any],
    get_declarer_id: Callable[[], str],
) -> dict[str, Any]:
    """Compile friendly or Core boundary input into a Core 0.6.0 declaration."""
    if raw is None:
        return {"state": "none", "value": None}
    if _is_core_declaration(raw):
        state = raw["state"]
        if state in UNPROVIDED_DECLARATION_STATES:
            return {"state": state, "value": None}
        if state == "provided" and isinstance(raw.get("value"), list) and raw["value"]:
            return json.loads(json.dumps(raw, ensure_ascii=False))
        raise AuthoringError(
            "KDNA_AUTHORING_BOUNDARY_INVALID",
            "boundaries declaration must have a valid state and non-empty value when provided",
            field=field,
        )
    items: list[Any]
    if isinstance(raw, str):
        text = _text(raw)
        if not text:
            return {"state": "none", "value": None}
        items = [text]
    elif isinstance(raw, list):
        items = [item for item in raw if item is not None and (not isinstance(item, str) or _text(item))]
        if not items:
            return {"state": "none", "value": None}
    else:
        raise AuthoringError(
            "KDNA_AUTHORING_BOUNDARY_INVALID",
            "boundaries must be a string, array of strings/objects, or Core declaration",
            field=field,
        )

    declarer_id = get_declarer_id()
    compiled: list[dict[str, Any]] = []
    for idx, item in enumerate(items, start=1):
        default_id = f"boundary:{id_prefix}" if len(items) == 1 else f"boundary:{id_prefix}:{idx}"
        if isinstance(item, str):
            compiled.append(
                {
                    "id": default_id,
                    "effect": "limit",
                    "statement": _text(item),
                    "declared_by": declarer_id,
                    "applies_to": applies_to,
                    "exception_refs": [],
                }
            )
        elif isinstance(item, dict):
            stmt = _require_text(
                item.get("statement"),
                "KDNA_AUTHORING_BOUNDARY_INVALID",
                f"{field}[{idx - 1}].statement",
                "boundary statement must be non-empty",
            )
            effect = _text(item.get("effect")) or "limit"
            if effect not in BOUNDARY_EFFECTS:
                raise AuthoringError(
                    "KDNA_AUTHORING_BOUNDARY_INVALID",
                    f"boundary effect must be one of {sorted(BOUNDARY_EFFECTS)}",
                    field=f"{field}[{idx - 1}].effect",
                    detail={"value": effect},
                )
            bid = _text(item.get("id")) or default_id
            declared_by = _text(item.get("declared_by")) or declarer_id
            exc_refs = list(item.get("exception_refs") or [])
            compiled.append(
                {
                    "id": bid,
                    "effect": effect,
                    "statement": stmt,
                    "declared_by": declared_by,
                    "applies_to": item.get("applies_to") or applies_to,
                    "exception_refs": exc_refs,
                }
            )
        else:
            raise AuthoringError(
                "KDNA_AUTHORING_BOUNDARY_INVALID",
                "each boundary entry must be a string or object",
                field=f"{field}[{idx - 1}]",
            )
    return {"state": "provided", "value": compiled}


def _compile_exceptions(
    raw: Any,
    *,
    field: str,
    id_prefix: str,
    owner_ref: dict[str, str],
    applies_to: dict[str, Any],
    boundaries_decl: dict[str, Any],
    language: str,
    get_declarer_id: Callable[[], str],
    conditions_out: list[dict[str, Any]],
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Compile friendly or Core exceptions; links boundary_ref & conditions.

    Returns ``(declaration_wrapper, compiled_list)``.
    """
    if raw is None:
        return {"state": "none", "value": None}, []
    if _is_core_declaration(raw):
        state = raw["state"]
        if state in UNPROVIDED_DECLARATION_STATES:
            return {"state": state, "value": None}, []
        if state == "provided" and isinstance(raw.get("value"), list) and raw["value"]:
            copied = json.loads(json.dumps(raw["value"], ensure_ascii=False))
            return {"state": "provided", "value": copied}, copied
        raise AuthoringError(
            "KDNA_AUTHORING_EXCEPTION_INVALID",
            "exceptions declaration must have a valid state and non-empty value when provided",
            field=field,
        )
    if not isinstance(raw, list):
        raise AuthoringError(
            "KDNA_AUTHORING_EXCEPTION_INVALID",
            "exceptions must be a list of exception objects or a Core declaration",
            field=field,
        )
    if not raw:
        return {"state": "none", "value": None}, []

    zh = language.lower().startswith("zh")
    boundary_list = (
        boundaries_decl.get("value")
        if boundaries_decl.get("state") == "provided" and isinstance(boundaries_decl.get("value"), list)
        else []
    )
    if not boundary_list:
        raise AuthoringError(
            "KDNA_AUTHORING_EXCEPTION_BOUNDARY_REQUIRED",
            "exceptions require at least one declared boundary to qualify",
            field=field,
        )
    by_boundary_id = {b["id"]: b for b in boundary_list if isinstance(b, dict) and b.get("id")}
    default_boundary = boundary_list[0]
    declarer_id = get_declarer_id()
    compiled: list[dict[str, Any]] = []

    for idx, exc in enumerate(raw, start=1):
        item_field = f"{field}[{idx - 1}]"
        if not isinstance(exc, dict):
            raise AuthoringError(
                "KDNA_AUTHORING_EXCEPTION_INVALID",
                "each exception must be an object",
                field=item_field,
            )
        # Full Core Exception object pass-through
        if (
            isinstance(exc.get("when"), dict)
            and isinstance(exc.get("effect"), dict)
            and _text(exc.get("boundary_ref"))
            and _text(exc.get("statement"))
        ):
            item_copy = json.loads(json.dumps(exc, ensure_ascii=False))
            target_b = by_boundary_id.get(item_copy["boundary_ref"])
            if target_b is not None and item_copy["id"] not in target_b["exception_refs"]:
                target_b["exception_refs"].append(item_copy["id"])
            compiled.append(item_copy)
            continue

        when_text = _require_text(
            exc.get("when"),
            "KDNA_AUTHORING_EXCEPTION_INVALID",
            f"{item_field}.when",
            "exception.when must be a non-empty condition sentence",
        )
        then_raw = _text(exc.get("then"))
        replace_text = _text(exc.get("replace_boundary")) or _text(exc.get("replacement"))
        if not then_raw:
            then_kind = "replace_boundary" if replace_text else "waive"
        elif then_raw in ("waive", "replace_boundary", "replace_limit"):
            then_kind = "replace_boundary" if then_raw in ("replace_boundary", "replace_limit") else "waive"
        else:
            raise AuthoringError(
                "KDNA_AUTHORING_EXCEPTION_INVALID",
                "exception.then must be 'waive' or 'replace_boundary'",
                field=f"{item_field}.then",
                detail={"value": then_raw},
            )
        if then_kind == "replace_boundary" and not replace_text:
            raise AuthoringError(
                "KDNA_AUTHORING_EXCEPTION_INVALID",
                "exception with then='replace_boundary' requires replace_boundary text",
                field=f"{item_field}.replace_boundary",
            )

        target_boundary_ref = _text(exc.get("boundary_ref")) or default_boundary["id"]
        target_boundary = by_boundary_id.get(target_boundary_ref)
        if target_boundary is None:
            raise AuthoringError(
                "KDNA_AUTHORING_EXCEPTION_INVALID",
                f"exception references unknown boundary_ref {target_boundary_ref!r}",
                field=f"{item_field}.boundary_ref",
            )

        exc_id = _text(exc.get("id")) or f"exception:{id_prefix}:{idx}"
        cond_id = f"condition:{id_prefix}:exception:{idx}"
        conditions_out.append(
            {
                "id": cond_id,
                "owner_ref": owner_ref,
                "expression": {"kind": "interpreted", "statement": when_text},
            }
        )
        stmt = _text(exc.get("statement"))
        if not stmt:
            if then_kind == "replace_boundary":
                stmt = (
                    f"当{when_text}时，改用替代边界：{replace_text}"
                    if zh
                    else f"When {when_text}, replace the stated boundary with: {replace_text}"
                )
            else:
                stmt = (
                    f"当{when_text}时，豁免原边界限制。"
                    if zh
                    else f"When {when_text}, waive the stated boundary."
                )
        effect: dict[str, Any]
        if then_kind == "replace_boundary":
            effect = {
                "kind": "replace_limit",
                "replacement": {
                    "id": f"boundary:{id_prefix}:exception:{idx}:replacement",
                    "effect": "limit",
                    "statement": replace_text,
                    "declared_by": declarer_id,
                    "applies_to": applies_to,
                    "exception_refs": [],
                },
            }
        else:
            effect = {"kind": "waive"}

        if exc_id not in target_boundary["exception_refs"]:
            target_boundary["exception_refs"].append(exc_id)
        compiled.append(
            {
                "id": exc_id,
                "statement": stmt,
                "boundary_ref": target_boundary["id"],
                "applies_to": applies_to,
                "when": {"kind": "condition", "id": cond_id},
                "effect": effect,
            }
        )
    return {"state": "provided", "value": compiled}, compiled


def _compile_misuse(
    raw: Any,
    *,
    field: str,
    id_prefix: str,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Compile friendly or Core misuse warnings into both wrapper and list forms."""
    if raw is None:
        return {"state": "none", "value": None}, []
    if _is_core_declaration(raw):
        state = raw["state"]
        if state in UNPROVIDED_DECLARATION_STATES:
            return {"state": state, "value": None}, []
        if state == "provided" and isinstance(raw.get("value"), list) and raw["value"]:
            copied = json.loads(json.dumps(raw["value"], ensure_ascii=False))
            return {"state": "provided", "value": copied}, copied
        raise AuthoringError(
            "KDNA_AUTHORING_MISUSE_INVALID",
            "misuse declaration must have a valid state and non-empty value when provided",
            field=field,
        )
    items: list[Any]
    if isinstance(raw, str):
        text = _text(raw)
        if not text:
            return {"state": "none", "value": None}, []
        items = [text]
    elif isinstance(raw, list):
        items = [item for item in raw if item is not None and (not isinstance(item, str) or _text(item))]
        if not items:
            return {"state": "none", "value": None}, []
    else:
        raise AuthoringError(
            "KDNA_AUTHORING_MISUSE_INVALID",
            "misuse must be a string, array of strings/objects, or Core declaration",
            field=field,
        )
    compiled: list[dict[str, Any]] = []
    for idx, item in enumerate(items, start=1):
        if isinstance(item, str):
            compiled.append({"id": f"misuse:{id_prefix}:{idx}", "statement": _text(item)})
        elif isinstance(item, dict):
            stmt = _require_text(
                item.get("statement"),
                "KDNA_AUTHORING_MISUSE_INVALID",
                f"{field}[{idx - 1}].statement",
                "misuse statement must be non-empty",
            )
            mid = _text(item.get("id")) or f"misuse:{id_prefix}:{idx}"
            compiled.append({"id": mid, "statement": stmt})
        else:
            raise AuthoringError(
                "KDNA_AUTHORING_MISUSE_INVALID",
                "each misuse entry must be a string or object",
                field=f"{field}[{idx - 1}]",
            )
    return {"state": "provided", "value": compiled}, compiled


def _judgment(
    issue: dict[str, Any],
    *,
    index: int,
    language: str,
    choice: str,
    draft_summary: str,
    title: str,
    actor_ids: list[str],
    get_declarer_id: Optional[Callable[[], str]] = None,
    conditions_out: Optional[list[dict[str, Any]]] = None,
    reasons_out: Optional[list[dict[str, Any]]] = None,
    examples_out: Optional[list[dict[str, Any]]] = None,
    source_uses_out: Optional[list[dict[str, Any]]] = None,
    valid_source_ids: Optional[set[str]] = None,
) -> tuple[dict[str, Any], str]:
    if not isinstance(issue, dict):
        raise AuthoringError(
            "KDNA_AUTHORING_JUDGMENT_INVALID",
            "each draft issue must be an object",
            field=f"draft.issues[{index}]",
        )
    question = _require_text(
        issue.get("question") or issue.get("focus"),
        "KDNA_AUTHORING_JUDGMENT_INVALID",
        f"draft.issues[{index}].question",
        "each issue needs a non-empty question",
    )
    judgment_text = _require_text(
        issue.get("judgment") or issue.get("statement"),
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
            raw_ao = issue.get("answer_other")
            if isinstance(raw_ao, str) and _text(raw_ao):
                zh = language.lower().startswith("zh")
                answer_other = {
                    "name": "开放待定议题" if zh else "Open / undecided question",
                    "definition": _text(raw_ao),
                    "exclusion_reason": (
                        "该议题目前仍为作者明确保留的开放或待定问题，暂不归入已定型的标准回答类别。"
                        if zh
                        else "The author explicitly left this question open or undecided rather than forcing a settled answer kind."
                    ),
                }
            else:
                answer_other = _validate_definition(
                    raw_ao,
                    f"draft.issues[{index}].answer_other",
                )
        elif issue_choice == "uncertain":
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
    conditions_text = _text(issue.get("conditions")) or _text(issue.get("applies_when"))
    contract = _result_contract(judgment_id)
    contract_id = contract["id"]

    method_obj, _method_term = _compile_method(
        issue,
        index=index,
        language=language,
        judgment_id=judgment_id,
        why=why,
    )

    local_conditions = conditions_out if conditions_out is not None else []
    declarer_getter = get_declarer_id or (lambda: _DEFAULT_DECLARER["id"])
    applies_to = {"kind": "judgments", "judgment_refs": [judgment_id]}

    boundaries_decl = _compile_boundaries(
        issue.get("boundaries"),
        field=f"draft.issues[{index}].boundaries",
        id_prefix=judgment_id,
        applies_to=applies_to,
        get_declarer_id=declarer_getter,
    )
    exceptions_decl, _ = _compile_exceptions(
        issue.get("exceptions"),
        field=f"draft.issues[{index}].exceptions",
        id_prefix=judgment_id,
        owner_ref={"kind": "judgment", "id": judgment_id},
        applies_to=applies_to,
        boundaries_decl=boundaries_decl,
        language=language,
        get_declarer_id=declarer_getter,
        conditions_out=local_conditions,
    )
    misuse_decl, _ = _compile_misuse(
        issue.get("misuse"),
        field=f"draft.issues[{index}].misuse",
        id_prefix=judgment_id,
    )

    reason_refs: list[str] = []
    if reasons_out is not None and isinstance(issue.get("reasons"), list):
        first_comp = (
            [method_obj["components"][0]["id"]]
            if method_obj.get("components")
            else []
        )
        for r_idx, r_item in enumerate(issue["reasons"], start=1):
            if isinstance(r_item, str):
                r_stmt = _text(r_item)
                r_role = "support"
            elif isinstance(r_item, dict):
                r_stmt = _text(r_item.get("statement"))
                r_role = _text(r_item.get("role")) or "support"
                if r_role not in REASON_ROLES:
                    raise AuthoringError(
                        "KDNA_AUTHORING_REASON_INVALID",
                        f"reason role must be one of {sorted(REASON_ROLES)}",
                        field=f"draft.issues[{index}].reasons[{r_idx - 1}].role",
                    )
            else:
                continue
            if not r_stmt:
                continue
            rid = f"reason:{judgment_id}:{r_idx}"
            reason_refs.append(rid)
            reasons_out.append(
                {
                    "id": rid,
                    "role": r_role,
                    "judgment_ref": judgment_id,
                    "statement": r_stmt,
                    "component_refs": list(first_comp),
                }
            )

    if source_uses_out is not None and isinstance(issue.get("source_refs"), list):
        for s_idx, src_ref in enumerate(issue["source_refs"], start=1):
            src_id = _text(src_ref)
            if not src_id:
                continue
            if valid_source_ids is not None and src_id not in valid_source_ids:
                raise AuthoringError(
                    "KDNA_AUTHORING_SOURCE_REF_UNKNOWN",
                    f"source_ref {src_id!r} does not match any declared source id",
                    field=f"draft.issues[{index}].source_refs[{s_idx - 1}]",
                    detail={"source_ref": src_id},
                )
            source_uses_out.append(
                {
                    "id": f"source-use:{judgment_id}:{s_idx}",
                    "role": "support",
                    "source_ref": src_id,
                    "target_kind": "judgment",
                    "target_ref": judgment_id,
                }
            )

    if examples_out is not None and isinstance(issue.get("example"), dict):
        ex = issue["example"]
        ex_summary = _text(ex.get("summary"))
        ex_context = _text(ex.get("context"))
        ex_application = _text(ex.get("application"))
        ex_result = _text(ex.get("result"))
        if ex_summary and ex_context and ex_application and ex_result:
            ex_input = _text(ex.get("input"))
            zh = language.lower().startswith("zh")
            full_context = (
                f"{ex_context}\n{'输入：' if zh else 'Input: '}{ex_input}"
                if ex_input
                else ex_context
            )
            examples_out.append(
                {
                    "id": f"example:{judgment_id}",
                    "title": ex_summary,
                    "kind": "illustrative",
                    "context": full_context,
                    "input_refs": [],
                    "adopted_judgments": [{"kind": "local", "judgment_id": judgment_id}],
                    "application": ex_application,
                    "results": [
                        {
                            "id": f"example-result:{judgment_id}",
                            "kind": "disposition",
                            "statement": ex_result,
                        }
                    ],
                }
            )

    scope_statement = conditions_text or draft_summary or title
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
        "method": method_obj,
        "material_refs": [],
        "reason_refs": reason_refs,
        "parent_ref": None,
        "ports": [],
        "inputs": [],
        "content_uses": [],
        "boundaries": boundaries_decl,
        "exceptions": exceptions_decl,
        "misuse": misuse_decl,
        "extensions": [],
    }
    if form == "conclusion":
        judgment["result"] = {
            "contract_ref": contract_id,
            "result_type": {"term": "text", "vocabulary": "core"},
            "value": {"kind": "text", "value": judgment_text},
        }
    else:
        raw_fr = issue.get("formation_rule")
        fr_statement = judgment_text
        fr_condition_refs: list[dict[str, str]] = []
        if isinstance(raw_fr, str) and _text(raw_fr):
            fr_statement = _text(raw_fr)
        elif isinstance(raw_fr, dict):
            fr_statement = _text(raw_fr.get("statement")) or judgment_text
            if isinstance(raw_fr.get("conditions"), list):
                for c_idx, c_stmt in enumerate(raw_fr["conditions"], start=1):
                    c_text = _text(c_stmt)
                    if not c_text:
                        continue
                    cid = f"condition:{judgment_id}:rule:{c_idx}"
                    local_conditions.append(
                        {
                            "id": cid,
                            "owner_ref": {"kind": "judgment", "id": judgment_id},
                            "expression": {"kind": "interpreted", "statement": c_text},
                        }
                    )
                    fr_condition_refs.append({"kind": "condition", "id": cid})
        judgment["formation_rule"] = {
            "statement": fr_statement,
            "condition_refs": fr_condition_refs,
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
_DEFAULT_DECLARER = {"id": "actor:work:declarer", "kind": "anonymous"}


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


def _compile_sources(raw_sources: Any) -> list[dict[str, Any]]:
    if raw_sources is None:
        return []
    if not isinstance(raw_sources, list):
        raise AuthoringError(
            "KDNA_AUTHORING_SOURCES_INVALID",
            "draft.sources must be an array of source objects",
            field="draft.sources",
        )
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for idx, src in enumerate(raw_sources):
        if not isinstance(src, dict):
            raise AuthoringError(
                "KDNA_AUTHORING_SOURCES_INVALID",
                "each source must be an object",
                field=f"draft.sources[{idx}]",
            )
        sid = _require_text(
            src.get("id"),
            "KDNA_AUTHORING_SOURCES_INVALID",
            f"draft.sources[{idx}].id",
            "each source needs a non-empty id",
        )
        if sid in seen:
            raise AuthoringError(
                "KDNA_AUTHORING_SOURCES_INVALID",
                f"duplicate source id {sid!r}",
                field=f"draft.sources[{idx}].id",
            )
        seen.add(sid)
        identity = _require_text(
            src.get("identity"),
            "KDNA_AUTHORING_SOURCES_INVALID",
            f"draft.sources[{idx}].identity",
            "each source needs a non-empty identity",
        )
        uri = _text(src.get("uri"))
        if uri and uri not in identity:
            identity = f"{identity} ({uri})"
        entry: dict[str, Any] = {"id": sid, "identity": identity}
        display_name = _text(src.get("name")) or _text(src.get("title"))
        if display_name:
            entry["name"] = display_name
        version = _text(src.get("version"))
        if version:
            entry["version"] = version
        digest = _text(src.get("digest"))
        if digest:
            entry["digest"] = digest
        out.append(entry)
    return out


def _compile_lineage(raw_lineage: Any) -> list[dict[str, Any]]:
    if raw_lineage is None:
        return []
    if not isinstance(raw_lineage, list):
        raise AuthoringError(
            "KDNA_AUTHORING_LINEAGE_INVALID",
            "draft.lineage must be an array of lineage entries",
            field="draft.lineage",
        )
    out: list[dict[str, Any]] = []
    for idx, lin in enumerate(raw_lineage):
        if not isinstance(lin, dict):
            raise AuthoringError(
                "KDNA_AUTHORING_LINEAGE_INVALID",
                "each lineage entry must be an object",
                field=f"draft.lineage[{idx}]",
            )
        src_id = _require_text(
            lin.get("source_asset_id"),
            "KDNA_AUTHORING_LINEAGE_INVALID",
            f"draft.lineage[{idx}].source_asset_id",
            "lineage.source_asset_id must be non-empty",
        )
        src_ver = _require_text(
            lin.get("source_version"),
            "KDNA_AUTHORING_LINEAGE_INVALID",
            f"draft.lineage[{idx}].source_version",
            "lineage.source_version must be non-empty",
        )
        rel = lin.get("relationship")
        if isinstance(rel, str) and _text(rel):
            rel_obj: dict[str, str] = {"term": _text(rel)}
        elif isinstance(rel, dict) and _text(rel.get("term")):
            rel_obj = {"term": _text(rel["term"])}
            if _text(rel.get("vocabulary")):
                rel_obj["vocabulary"] = _text(rel["vocabulary"])
        else:
            raise AuthoringError(
                "KDNA_AUTHORING_LINEAGE_INVALID",
                "lineage.relationship must be a non-empty string or {term, vocabulary?}",
                field=f"draft.lineage[{idx}].relationship",
            )
        out.append(
            {
                "source_asset_id": src_id,
                "source_version": src_ver,
                "relationship": rel_obj,
            }
        )
    return out


def _compile_relationships(
    raw_rels: Any,
    valid_judgment_ids: set[str],
) -> list[dict[str, Any]]:
    if raw_rels is None:
        return []
    if not isinstance(raw_rels, list):
        raise AuthoringError(
            "KDNA_AUTHORING_RELATIONSHIP_INVALID",
            "draft.relationships must be an array",
            field="draft.relationships",
        )
    out: list[dict[str, Any]] = []
    for idx, rel in enumerate(raw_rels):
        rfield = f"draft.relationships[{idx}]"
        if not isinstance(rel, dict):
            raise AuthoringError(
                "KDNA_AUTHORING_RELATIONSHIP_INVALID",
                "each relationship must be an object",
                field=rfield,
            )
        # Pass through already-compiled Core relationship objects.
        if (
            isinstance(rel.get("kind"), dict)
            and isinstance(rel.get("participants"), list)
            and len(rel["participants"]) == 2
        ):
            out.append(json.loads(json.dumps(rel, ensure_ascii=False)))
            continue
        kind = _text(rel.get("kind"))
        if kind not in RELATIONSHIP_TUPLES:
            raise AuthoringError(
                "KDNA_AUTHORING_RELATIONSHIP_INVALID",
                f"relationship.kind must be one of {sorted(RELATIONSHIP_TUPLES)}",
                field=f"{rfield}.kind",
                detail={"value": kind},
            )
        src = _require_text(
            rel.get("from"),
            "KDNA_AUTHORING_RELATIONSHIP_INVALID",
            f"{rfield}.from",
            "relationship.from must name a judgment id",
        )
        dst = _require_text(
            rel.get("to"),
            "KDNA_AUTHORING_RELATIONSHIP_INVALID",
            f"{rfield}.to",
            "relationship.to must name a judgment id",
        )
        if src == dst:
            raise AuthoringError(
                "KDNA_AUTHORING_RELATIONSHIP_INVALID",
                "relationship cannot link a judgment to itself",
                field=rfield,
            )
        for endpoint_name, endpoint_id in (("from", src), ("to", dst)):
            if endpoint_id not in valid_judgment_ids:
                raise AuthoringError(
                    "KDNA_AUTHORING_RELATIONSHIP_INVALID",
                    f"relationship.{endpoint_name} references unknown judgment id {endpoint_id!r}",
                    field=f"{rfield}.{endpoint_name}",
                )
        stmt = _require_text(
            rel.get("statement"),
            "KDNA_AUTHORING_RELATIONSHIP_INVALID",
            f"{rfield}.statement",
            "relationship.statement must be non-empty",
        )
        spec = RELATIONSHIP_TUPLES[kind]
        rid = _text(rel.get("id")) or f"rel:{idx + 1}:{kind}"
        out.append(
            {
                "id": rid,
                "kind": {"term": kind},
                "direction": spec["direction"],
                "participants": [
                    {"role": {"term": spec["from_role"]}, "judgment_ref": src},
                    {"role": {"term": spec["to_role"]}, "judgment_ref": dst},
                ],
                "operator": {"term": spec["operator"]},
                "effect": {"term": spec["effect"]},
                "statement": stmt,
            }
        )
    return out


def _compile_reading_sections(
    raw_sections: Any,
    judgments: list[dict[str, Any]],
    language: str,
) -> tuple[list[dict[str, Any]], list[str], list[dict[str, Any]]]:
    """Encode ``kdna.reading-sections/1`` and align ``reading_order`` + judgment order.

    Returns ``(extensions, reading_order, ordered_judgments)``.
    """
    if not raw_sections:
        return [], [j["id"] for j in judgments], judgments
    if not isinstance(raw_sections, list):
        raise AuthoringError(
            "KDNA_AUTHORING_SECTIONS_INVALID",
            "draft.sections must be an array",
            field="draft.sections",
        )
    by_id = {j["id"]: j for j in judgments}
    assigned: list[str] = []
    seen_assigned: set[str] = set()
    items: list[dict[str, Any]] = []
    cursor = 1
    for idx, sec in enumerate(raw_sections):
        sfield = f"draft.sections[{idx}]"
        if not isinstance(sec, dict):
            raise AuthoringError(
                "KDNA_AUTHORING_SECTIONS_INVALID",
                "each section must be an object",
                field=sfield,
            )
        sec_title = _require_text(
            sec.get("title"),
            "KDNA_AUTHORING_SECTIONS_INVALID",
            f"{sfield}.title",
            "section.title must be non-empty",
        )
        jids = sec.get("judgments")
        if not isinstance(jids, list) or not jids:
            raise AuthoringError(
                "KDNA_AUTHORING_SECTIONS_INVALID",
                "section.judgments must be a non-empty list of judgment ids",
                field=f"{sfield}.judgments",
            )
        clean_jids: list[str] = []
        for j_idx, jid_raw in enumerate(jids):
            jid = _require_text(
                jid_raw,
                "KDNA_AUTHORING_SECTIONS_INVALID",
                f"{sfield}.judgments[{j_idx}]",
                "judgment id in section must be non-empty",
            )
            if jid not in by_id:
                raise AuthoringError(
                    "KDNA_AUTHORING_SECTIONS_INVALID",
                    f"section references unknown judgment id {jid!r}",
                    field=f"{sfield}.judgments[{j_idx}]",
                )
            if jid in seen_assigned:
                raise AuthoringError(
                    "KDNA_AUTHORING_SECTIONS_INVALID",
                    f"judgment id {jid!r} appears in more than one section",
                    field=f"{sfield}.judgments[{j_idx}]",
                )
            seen_assigned.add(jid)
            assigned.append(jid)
            clean_jids.append(jid)

        start = cursor
        end = cursor + len(clean_jids) - 1
        cursor = end + 1
        sec_id = _text(sec.get("id")) or f"section:{idx + 1}"
        sec_num = _text(sec.get("number")) or str(idx + 1)
        sec_range = _text(sec.get("range")) or (
            f"#{start:02d}" if start == end else f"#{start:02d}–#{end:02d}"
        )
        items.append(
            {
                "kind": "record",
                "fields": [
                    {"name": "id", "value": {"kind": "text", "value": sec_id}},
                    {"name": "number", "value": {"kind": "text", "value": sec_num}},
                    {"name": "title", "value": {"kind": "text", "value": sec_title}},
                    {"name": "range", "value": {"kind": "text", "value": sec_range}},
                    {
                        "name": "judgment_ids",
                        "value": {
                            "kind": "list",
                            "items": [{"kind": "text", "value": jid} for jid in clean_jids],
                        },
                    },
                ],
            }
        )

    unassigned = [j["id"] for j in judgments if j["id"] not in seen_assigned]
    if unassigned:
        raise AuthoringError(
            "KDNA_AUTHORING_SECTIONS_INCOMPLETE",
            f"sections must cover every judgment; missing: {', '.join(unassigned)}",
            field="draft.sections",
            detail={"missing_judgments": unassigned},
        )
    zh = language.lower().startswith("zh")
    extension = {
        "id": "extension:reading-sections",
        "critical": False,
        "definition": "kdna.reading-sections/1",
        "value": {
            "kind": "record",
            "fields": [
                {"name": "semantic_inheritance", "value": {"kind": "text", "value": "none"}},
                {
                    "name": "note",
                    "value": {
                        "kind": "text",
                        "value": (
                            "仅用于阅读章节导航，不产生父子判断语义继承。"
                            if zh
                            else "Used strictly for chapter navigation in readers; introduces no parent-child semantic inheritance."
                        ),
                    },
                },
                {"name": "sections", "value": {"kind": "list", "items": items}},
            ],
        },
    }
    ordered = [by_id[jid] for jid in assigned]
    return [extension], assigned, ordered


def _collect_keywords(draft: dict[str, Any]) -> list[str]:
    """Collect explicit keywords + domain tag into a deduplicated manifest keyword list."""
    raw_keywords = draft.get("keywords")
    if raw_keywords is not None and not isinstance(raw_keywords, list):
        raise AuthoringError(
            "KDNA_AUTHORING_KEYWORDS_INVALID",
            "draft.keywords must be an array of strings",
            field="draft.keywords",
        )
    out: list[str] = []
    seen: set[str] = set()

    def _add(val: Any) -> None:
        text = _text(val)
        if text and text.lower() not in seen:
            seen.add(text.lower())
            out.append(text)

    domain_val = draft.get("domain")
    if isinstance(domain_val, str):
        _add(domain_val)
    elif isinstance(domain_val, list):
        for item in domain_val:
            _add(item)

    if isinstance(raw_keywords, list):
        for item in raw_keywords:
            if not isinstance(item, str):
                raise AuthoringError(
                    "KDNA_AUTHORING_KEYWORDS_INVALID",
                    "each keyword must be a string",
                    field="draft.keywords",
                )
            _add(item)
    return out


def _resolve_asset_type(draft: dict[str, Any]) -> str:
    """Enforce strict Protocol Neutrality on manifest.asset_type."""
    explicit = draft.get("asset_type")
    if explicit is not None:
        val = _text(explicit)
        if val not in ASSET_TYPES:
            raise AuthoringError(
                "KDNA_AUTHORING_ASSET_TYPE_INVALID",
                f"asset_type must be one of {sorted(ASSET_TYPES)}; non-standard types are forbidden",
                field="draft.asset_type",
                detail={"value": explicit, "allowed": sorted(ASSET_TYPES)},
            )
        return val
    return "sample" if draft.get("example") is True else "domain"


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

    Returns ``{"authored": ..., "mapping": ...}`` preserving all stated method
    terms, boundaries, exceptions, misuse warnings, keywords/domain tags,
    sections, relationships, structured sources/source_refs, reasons, examples,
    worldview/value_order, and lineage.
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

    asset_type = _resolve_asset_type(draft)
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
    actors: list[dict[str, Any]] = [creator] if creator else []
    subject_actor_ids: list[str] = []

    def _get_declarer_id() -> str:
        if creator:
            return creator["id"]
        if not any(a.get("id") == _DEFAULT_DECLARER["id"] for a in actors):
            actors.append(dict(_DEFAULT_DECLARER))
        return _DEFAULT_DECLARER["id"]

    explicit_sources = _compile_sources(draft.get("sources"))
    valid_source_ids = {s["id"] for s in explicit_sources}
    conditions: list[dict[str, Any]] = []
    reasons: list[dict[str, Any]] = []
    examples: list[dict[str, Any]] = []
    explicit_source_uses: list[dict[str, Any]] = []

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
            get_declarer_id=_get_declarer_id,
            conditions_out=conditions,
            reasons_out=reasons,
            examples_out=examples,
            source_uses_out=explicit_source_uses,
            valid_source_ids=valid_source_ids,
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

    pasted_sources, pasted_source_uses = _pasted_provenance(draft, issues, judgments, lang)
    all_sources = [*explicit_sources, *pasted_sources]
    all_source_uses = [*explicit_source_uses, *pasted_source_uses]

    relationships = _compile_relationships(draft.get("relationships"), seen_ids)
    extensions, reading_order, ordered_judgments = _compile_reading_sections(
        draft.get("sections"), judgments, lang
    )

    asset_boundaries_decl = _compile_boundaries(
        draft.get("boundaries"),
        field="draft.boundaries",
        id_prefix=slug,
        applies_to={"kind": "asset"},
        get_declarer_id=_get_declarer_id,
    )
    _, asset_exceptions_list = _compile_exceptions(
        draft.get("exceptions"),
        field="draft.exceptions",
        id_prefix=f"asset:{slug}",
        owner_ref={"kind": "asset", "id": asset_uid},
        applies_to={"kind": "asset"},
        boundaries_decl=asset_boundaries_decl,
        language=lang,
        get_declarer_id=_get_declarer_id,
        conditions_out=conditions,
    )
    _, asset_misuse_list = _compile_misuse(
        draft.get("misuse"),
        field="draft.misuse",
        id_prefix=f"asset:{slug}",
    )

    zh = lang.lower().startswith("zh")
    shared_declarations: list[dict[str, Any]] = []
    for key, kind, name_zh, name_en in (
        ("worldview", "worldview", "共同认识", "Shared Worldview"),
        ("value_order", "value_order", "取舍优先序", "Value Priority Order"),
    ):
        raw_vals = draft.get(key)
        if isinstance(raw_vals, list):
            clean_vals = [_text(v) for v in raw_vals if _text(v)]
            if clean_vals:
                decl_actor = _get_declarer_id()
                shared_declarations.append(
                    {
                        "id": f"shared:{kind.replace('_', '-')}",
                        "kind": kind,
                        "name": name_zh if zh else name_en,
                        "subject": {
                            "actor_ids": [decl_actor],
                            "statement": (
                                f"「{title}」声明的{name_zh}。"
                                if zh
                                else f"{name_en} declared in \"{title}\"."
                            ),
                        },
                        "applies_to": {"kind": "asset"},
                        "value": clean_vals,
                    }
                )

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

    explicit_hq = _text(draft.get("highest_question"))
    highest_question = explicit_hq or ordered_judgments[0]["focus"]
    summary_text = summary or title
    scope_statement = _text(draft.get("scope")) or summary_text
    timestamp = _normalize_timestamp(now)
    domain_note = _text(draft.get("domain"))

    # Keep neutralized personal-asset outer manifests strictly non-identifying.
    is_neutralized_personal = (
        title == PROTECTED_NEUTRAL_TITLE and summary == PROTECTED_NEUTRAL_SUMMARY
    )
    keywords = [] if is_neutralized_personal else _collect_keywords(draft)
    lineage = _compile_lineage(draft.get("lineage"))
    description = "" if is_neutralized_personal else _text(draft.get("description"))

    manifest: dict[str, Any] = {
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
        "lineage": lineage,
        "history": {
            "coverage": "complete",
            "statement": f"Initial authored asset created from Work Studio draft {draft_id}.",
            "entries": [],
        },
    }
    if creator:
        manifest["creator"] = creator
    if keywords:
        manifest["keywords"] = keywords
    if description:
        manifest["description"] = description
    raw_license = draft.get("license")
    if isinstance(raw_license, str) and _text(raw_license):
        manifest["license"] = {"identifier": _text(raw_license)}
    elif isinstance(raw_license, dict) and _text(raw_license.get("identifier")):
        lic_obj: dict[str, str] = {"identifier": _text(raw_license["identifier"])}
        if _text(raw_license.get("uri")):
            lic_obj["uri"] = _text(raw_license["uri"])
        manifest["license"] = lic_obj

    payload: dict[str, Any] = {
        "profile": PROFILE,
        "profile_version": PROFILE_VERSION,
        "asset": {
            "asset_id": resolved_asset_id,
            "asset_version": version,
            "judgment_version": version,
        },
        "actors": actors,
        "scope": {"statement": scope_statement},
        "declarations": {
            "highest_question": {"state": "provided", "value": highest_question},
            "boundaries": asset_boundaries_decl,
        },
        "kernel": {"purpose": {"kind": "summary"}, "foundation_refs": []},
        "contracts": [],
        "conditions": conditions,
        "shared_declarations": shared_declarations,
        "materials": [],
        "reasons": reasons,
        "sources": all_sources,
        "source_uses": all_source_uses,
        "resources": [],
        "relationships": relationships,
        "dependencies": [],
        "examples": examples,
        "exceptions": asset_exceptions_list,
        "misuse": asset_misuse_list,
        "reading_order": reading_order,
        "extensions": extensions,
        "judgments": ordered_judgments,
        "asset_capability": capability,
    }
    if allow_material_exceptions:
        by_jid = {j["id"]: j for j in ordered_judgments}
        for index, issue in enumerate(issues):
            jid = _text(issue.get("id")) or f"j:{index + 1}"
            judgment = by_jid.get(jid)
            if judgment is None:
                continue
            if issue.get("material_source_digest") and judgment.get("exceptions") == {"state": "none", "value": None}:
                judgment["exceptions"] = {"state": "unknown", "value": None}
            _apply_replacement_limit(payload, judgment, issue, index=index)
    authored = {"manifest": manifest, "payload": payload, "members": member_list}

    method_terms = sorted({j["method"]["method"]["term"] for j in ordered_judgments})
    notes = [
        f"asset_type:{asset_type}",
        f"relation:{relation}",
        (
            "method:other (absence encoding; no method term was stated)"
            if method_terms == ["other"]
            else f"method:{','.join(method_terms)}"
        ),
        f"answer_kind:{','.join(sorted({j['answer_kind'] for j in ordered_judgments}))}",
        (
            "highest_question:explicit"
            if explicit_hq
            else "highest_question:first issue question (the draft has no explicit highest-question field)"
        ),
        f"author:{actor_id}" if actor_id else "author:none",
        f"members:{len(member_list)}",
        "source_note:issue.source is free text and is not mapped to structured KDNA sources",
    ]
    if keywords:
        notes.append(f"keywords:{','.join(keywords)}")
    if explicit_sources:
        notes.append(f"structured_sources:{len(explicit_sources)}")
    if pasted_source_uses:
        notes.append(f"pasted_material_source:{len(pasted_source_uses)} judgment references")
    if relationships:
        notes.append(f"relationships:{len(relationships)}")
    if extensions:
        notes.append(f"sections:{len(draft.get('sections') or [])}")
    if lineage:
        notes.append(f"lineage:{len(lineage)}")
    if answer_kind_defaulted:
        notes.append("answer_kind_defaults:conclusion=preference,rule=guidance")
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
            "judgment_ids": [judgment["id"] for judgment in ordered_judgments],
            "keywords": keywords,
            "notes": notes,
        },
    }


def build_kdna_draft(
    draft: dict[str, Any],
    *,
    language: Optional[str] = None,
    asset_id: Optional[str] = None,
    author_name: Optional[str] = None,
    choice: Optional[str] = None,
    now: Optional[str] = None,
) -> dict[str, Any]:
    """Build a canonical ``kdna.draft/1`` document for ``@aikdna/kdna-cli@0.47.5``.

    If ``draft`` is already a ``kdna.draft/1`` document, validates its ``asset.type``
    for Protocol Neutrality and returns a deep copy. Otherwise maps a Work Studio
    draft into the official ``kdna.draft/1`` schema.
    """
    if not isinstance(draft, dict):
        raise AuthoringError(
            "KDNA_AUTHORING_DRAFT_INVALID",
            "draft must be an object",
            field="draft",
        )
    if draft.get("format") == DRAFT_FORMAT:
        copied = json.loads(json.dumps(draft, ensure_ascii=False))
        asset_block = copied.get("asset")
        if isinstance(asset_block, dict) and asset_block.get("type") is not None:
            atype = _text(asset_block.get("type"))
            if atype not in ASSET_TYPES:
                raise AuthoringError(
                    "KDNA_AUTHORING_ASSET_TYPE_INVALID",
                    f"asset.type must be one of {sorted(ASSET_TYPES)}",
                    field="asset.type",
                    detail={"value": asset_block.get("type"), "allowed": sorted(ASSET_TYPES)},
                )
        return copied

    lang = _require_text(
        language or draft.get("language"),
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
    summary = _text(draft.get("summary")) or title
    version, _ = normalize_version(draft.get("version") or "0.1.0")
    issues = draft.get("issues")
    if not isinstance(issues, list) or not issues:
        raise AuthoringError(
            "KDNA_AUTHORING_JUDGMENT_REQUIRED",
            "draft.issues must contain at least one judgment",
            field="draft.issues",
        )

    asset_type = _resolve_asset_type(draft)
    raw_id = _text(asset_id) or _text(draft.get("id")) or title
    if raw_id.startswith("asset:"):
        raw_id = raw_id[len("asset:") :]
    slug = _slug(raw_id, "work-asset")
    if not _DRAFT_SLUG_RE.match(slug):
        slug = f"a-{slug}"

    actor_display = _text(author_name) or _text(draft.get("author")) or "Author"
    actors = [{"id": "author", "name": actor_display, "kind": "person"}]

    keywords = _collect_keywords(draft)
    asset_block: dict[str, Any] = {
        "id": slug,
        "type": asset_type,
        "title": title,
        "summary": summary,
        "language": lang,
        "version": version,
    }
    if _text(draft.get("description")):
        asset_block["description"] = _text(draft.get("description"))
    if keywords:
        asset_block["keywords"] = keywords
    raw_license = draft.get("license")
    if isinstance(raw_license, str) and _text(raw_license):
        asset_block["license"] = {"identifier": _text(raw_license)}
    elif isinstance(raw_license, dict) and _text(raw_license.get("identifier")):
        asset_block["license"] = dict(raw_license)
    lineage = _compile_lineage(draft.get("lineage"))
    if lineage:
        asset_block["lineage"] = lineage

    draft_judgments: list[dict[str, Any]] = []
    choice_text = _text(choice) or _text(draft.get("choice"))
    for idx, issue in enumerate(issues):
        if not isinstance(issue, dict):
            raise AuthoringError(
                "KDNA_AUTHORING_JUDGMENT_INVALID",
                "each draft issue must be an object",
                field=f"draft.issues[{idx}]",
            )
        jid = _text(issue.get("id")) or f"j:{idx + 1}"
        focus = _require_text(
            issue.get("question") or issue.get("focus"),
            "KDNA_AUTHORING_JUDGMENT_INVALID",
            f"draft.issues[{idx}].question",
            "each issue needs a non-empty question",
        )
        statement = _require_text(
            issue.get("judgment") or issue.get("statement"),
            "KDNA_AUTHORING_JUDGMENT_INVALID",
            f"draft.issues[{idx}].judgment",
            "each issue needs a non-empty judgment",
        )
        form = _text(issue.get("form")) or _default_form()
        if form not in FORM_CAPABILITY:
            raise AuthoringError(
                "KDNA_AUTHORING_FORM_INVALID",
                "judgment form must be 'conclusion' or 'rule'",
                field=f"draft.issues[{idx}].form",
            )
        issue_choice = _text(issue.get("choice")) or choice_text
        answer_kind = _text(issue.get("answer_kind")) or _default_answer_kind(form, issue_choice)
        if answer_kind not in ANSWER_KINDS:
            raise AuthoringError(
                "KDNA_AUTHORING_ANSWER_KIND_INVALID",
                "answer_kind is not in the Core AnswerKind enum",
                field=f"draft.issues[{idx}].answer_kind",
            )
        applies_when = _text(issue.get("conditions")) or _text(issue.get("applies_when")) or summary
        jdoc: dict[str, Any] = {
            "id": jid,
            "focus": focus,
            "statement": statement,
            "applies_when": applies_when,
            "form": form,
            "answer_kind": answer_kind,
        }
        if form == "rule":
            jdoc["formation_rule"] = issue.get("formation_rule") or statement
        if answer_kind == "other":
            jdoc["answer_other"] = issue.get("answer_other") or _answer_other(lang)
        # Map method (stated or explicit other)
        if issue.get("method") is not None:
            jdoc["method"] = issue["method"]
        elif _text(issue.get("method_term")):
            term = _text(issue["method_term"])
            if isinstance(issue.get("method_roles"), dict) and issue["method_roles"]:
                jdoc["method"] = {"term": term, "roles": dict(issue["method_roles"])}
            else:
                jdoc["method"] = term
        elif _text(issue.get("why")):
            jdoc["method"] = {
                "term": "other",
                "roles": {
                    "method_description": _absence_text(lang, "method_statement"),
                    "basis": _text(issue["why"]),
                    "relation": _absence_text(lang, "relation_statement"),
                },
                "other": _other_definition(lang),
            }
        # Map optional boundaries / exceptions / misuse / reasons / source_refs / example
        if issue.get("boundaries"):
            b = issue["boundaries"]
            jdoc["boundaries"] = "; ".join(_text(x) for x in b if _text(x)) if isinstance(b, list) else _text(b)
        if isinstance(issue.get("exceptions"), list) and issue["exceptions"]:
            jdoc["exceptions"] = issue["exceptions"]
        if issue.get("misuse"):
            m = issue["misuse"]
            jdoc["misuse"] = [_text(m)] if isinstance(m, str) else [_text(x) for x in m if _text(x)]
        if isinstance(issue.get("reasons"), list) and issue["reasons"]:
            jdoc["reasons"] = issue["reasons"]
        if isinstance(issue.get("source_refs"), list) and issue["source_refs"]:
            jdoc["source_refs"] = issue["source_refs"]
        if isinstance(issue.get("example"), dict):
            jdoc["example"] = issue["example"]
        draft_judgments.append(jdoc)

    raw_asset_boundaries = draft.get("boundaries")
    if isinstance(raw_asset_boundaries, list):
        asset_boundaries: Optional[str] = "; ".join(_text(x) for x in raw_asset_boundaries if _text(x)) or None
    elif isinstance(raw_asset_boundaries, str):
        asset_boundaries = _text(raw_asset_boundaries) or None
    else:
        asset_boundaries = None

    doc: dict[str, Any] = {
        "format": DRAFT_FORMAT,
        "asset": asset_block,
        "scope": _text(draft.get("scope")) or summary,
        "actors": actors,
        "highest_question": _text(draft.get("highest_question")) or draft_judgments[0]["focus"],
        "boundaries": asset_boundaries,
        "judgments": draft_judgments,
    }
    if isinstance(draft.get("exceptions"), list) and draft["exceptions"]:
        doc["exceptions"] = draft["exceptions"]
    if draft.get("misuse"):
        m = draft["misuse"]
        doc["misuse"] = [_text(m)] if isinstance(m, str) else [_text(x) for x in m if _text(x)]
    if isinstance(draft.get("worldview"), list) and draft["worldview"]:
        doc["worldview"] = [_text(x) for x in draft["worldview"] if _text(x)]
    if isinstance(draft.get("value_order"), list) and draft["value_order"]:
        doc["value_order"] = [_text(x) for x in draft["value_order"] if _text(x)]
    if isinstance(draft.get("sources"), list) and draft["sources"]:
        doc["sources"] = draft["sources"]
    if isinstance(draft.get("sections"), list) and draft["sections"]:
        doc["sections"] = draft["sections"]
    if isinstance(draft.get("relationships"), list) and draft["relationships"]:
        doc["relationships"] = draft["relationships"]
    if now is not None:
        doc["timestamp"] = _normalize_timestamp(now)
    return doc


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


def compile_kdna_draft(
    draft_doc: dict[str, Any],
    *,
    work_dir: Optional[str | Path] = None,
) -> dict[str, Any]:
    """Compile a ``kdna.draft/1`` document via ``@aikdna/kdna-cli@0.47.5``."""
    try:
        validated_doc = build_kdna_draft(draft_doc)
    except AuthoringError as exc:
        return exc.as_dict()
    temp_context: Optional[tempfile.TemporaryDirectory[str]] = None
    try:
        if work_dir is None:
            temp_context = tempfile.TemporaryDirectory(prefix="kdna-work-compile-")
            base = Path(temp_context.name)
        else:
            base = Path(work_dir).expanduser()
            base.mkdir(parents=True, exist_ok=True)
        draft_path = base / DRAFT_NAME
        _write_private(draft_path, validated_doc)
        compiled = _native.compile_draft(str(draft_path))
        if not compiled.get("ok"):
            return _error(
                "KDNA_AUTHORING_COMPILE_FAILED",
                "native kdna.draft/1 compilation failed",
                stage="compile",
                detail={"compile": compiled},
            )
        return {
            "ok": True,
            "authored": compiled["authored"],
            "versions": compiled.get("versions"),
        }
    finally:
        if temp_context is not None:
            temp_context.cleanup()


def _install_created_file(
    *,
    output_path: Path,
    created: dict[str, Any],
    expected_asset_id: str,
    expected_version: str,
    lib: KdnaLibrary,
    source: str,
    retained: bool,
    mapping: Optional[dict[str, Any]],
) -> dict[str, Any]:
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
    evidence_output = evidence.get("output") if isinstance(evidence, dict) else None
    expected_hex = output.get("sha256") if isinstance(output, dict) else None
    if expected_hex and expected_hex != digest:
        _unlink(output_path)
        return _error(
            "KDNA_AUTHORING_OUTPUT_MISMATCH",
            "the created file does not match the create output digest",
            stage="create",
            detail={"expected": expected_hex, "actual": digest, "mapping": mapping},
        )
    expected_a = evidence_output.get("A") if isinstance(evidence_output, dict) else None
    if expected_a and expected_a != f"sha256:{digest}":
        _unlink(output_path)
        return _error(
            "KDNA_AUTHORING_OUTPUT_MISMATCH",
            "the created file does not match the creation evidence digest A",
            stage="create",
            detail={"expected": expected_a, "actual": f"sha256:{digest}", "mapping": mapping},
        )

    try:
        installed = lib.install(str(output_path), source=source, validator="native")
    except Exception as exc:  # noqa: BLE001
        _unlink(output_path)
        return _error(
            "KDNA_AUTHORING_INSTALL_FAILED",
            "the created asset could not be installed into the library",
            stage="install",
            detail={"error": str(exc), "create": _create_evidence(created), "mapping": mapping},
        )
    if not installed.get("ok"):
        _unlink(output_path)
        return _error(
            "KDNA_AUTHORING_INSTALL_FAILED",
            "the library rejected the created asset",
            stage="install",
            detail={"install": installed, "create": _create_evidence(created), "mapping": mapping},
        )

    entry = installed.get("entry") or {}
    expected_asset = f"sha256:{digest}"
    if (
        entry.get("asset_sha256") != expected_asset
        or (expected_asset_id and entry.get("asset_id") != expected_asset_id)
        or (expected_version and entry.get("version") != expected_version)
    ):
        _unlink(output_path)
        if expected_asset_id and expected_version:
            try:
                rollback = lib.uninstall(expected_asset_id, version=expected_version)
            except Exception as exc:  # noqa: BLE001
                rollback = {"ok": False, "error": str(exc)}
        else:
            rollback = {"ok": False, "error": "the created asset coordinate is missing from the manifest"}
        detail = {
            "entry_sha256": entry.get("asset_sha256"),
            "created_sha256": expected_asset,
            "entry_asset_id": entry.get("asset_id"),
            "entry_version": entry.get("version"),
            "created_asset_id": expected_asset_id,
            "created_version": expected_version,
            "rollback": rollback,
            "mapping": mapping,
        }
        if not rollback.get("ok"):
            return {
                "ok": False,
                "code": "KDNA_AUTHORING_INSTALL_PARTIAL",
                "error": "the library reported a mismatched entry and the target version could not be rolled back",
                "stage": "install",
                "installed_partial": True,
                "entry": entry,
                "rollback": rollback,
                "detail": detail,
            }
        return {
            "ok": False,
            "code": "KDNA_AUTHORING_INSTALL_MISMATCH",
            "error": "the library entry did not match the created file; the target version was rolled back",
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


def create_from_kdna_draft(
    draft_doc: dict[str, Any],
    *,
    library: Optional[KdnaLibrary] = None,
    source: str = "work-authoring",
    work_dir: Optional[str | Path] = None,
    mapping: Optional[dict[str, Any]] = None,
    install: bool = True,
    output_file: Optional[str | Path] = None,
) -> dict[str, Any]:
    """Create a Container 0.6.0 ``.kdna`` directly via ``kdna create --draft``."""
    try:
        validated_doc = build_kdna_draft(draft_doc)
    except AuthoringError as exc:
        return exc.as_dict()
    if validated_doc.get("format") != DRAFT_FORMAT:
        return _error(
            "KDNA_AUTHORING_DRAFT_INVALID",
            f"draft.format must be {DRAFT_FORMAT!r}",
            field="format",
        )
    asset_block = validated_doc.get("asset") or {}
    slug = _text(asset_block.get("id"))
    expected_asset_id = f"asset:{slug}" if slug and not slug.startswith("asset:") else slug
    expected_version = _text(asset_block.get("version"))

    temp_context: Optional[tempfile.TemporaryDirectory[str]] = None
    try:
        if work_dir is None:
            temp_context = tempfile.TemporaryDirectory(prefix="kdna-work-draft-")
            base = Path(temp_context.name)
            retained = False
        else:
            base = Path(work_dir).expanduser()
            base.mkdir(parents=True, exist_ok=True)
            retained = True
        draft_path = base / DRAFT_NAME
        output_path = Path(output_file).expanduser().resolve() if output_file else (base / OUTPUT_NAME)
        if output_path.exists():
            return _error(
                "KDNA_AUTHORING_OUTPUT_EXISTS",
                "the create target already exists; authoring never overwrites",
                stage="create",
                field="output",
                detail={"name": output_path.name},
            )
        output_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            _write_private(draft_path, validated_doc)
            created = _native.create(str(draft_path), str(output_path), draft=True)
        except _native.KdnaNativeError as exc:
            _unlink(output_path)
            return _error(
                "KDNA_AUTHORING_CREATE_FAILED",
                "native create --draft could not run",
                stage="create",
                detail={"create": exc.as_dict(), "mapping": mapping},
            )
        except Exception as exc:  # noqa: BLE001
            _unlink(output_path)
            return _error(
                "KDNA_AUTHORING_CREATE_FAILED",
                "native create --draft failed before producing an asset",
                stage="create",
                detail={"error": str(exc), "mapping": mapping},
            )
        if not created.get("ok"):
            _unlink(output_path)
            return _error(
                "KDNA_AUTHORING_CREATE_FAILED",
                "native create --draft rejected the kdna.draft/1 document",
                stage="create",
                detail={"create": created, "mapping": mapping},
            )
        if not install:
            if not output_path.is_file():
                return _error(
                    "KDNA_AUTHORING_CREATE_FAILED",
                    "native create --draft reported success without an output file",
                    stage="create",
                    detail={"create": created},
                )
            digest = _sha256(output_path)
            return {
                "ok": True,
                "asset_id": expected_asset_id,
                "version": expected_version,
                "path": str(output_path),
                "sha256": digest,
                "bytes": output_path.stat().st_size,
                "created": {
                    "status": created.get("status"),
                    "bytes": output_path.stat().st_size,
                    "sha256": digest,
                    "evidence": _create_evidence(created),
                },
                "mapping": mapping,
            }
        lib = library or KdnaLibrary()
        return _install_created_file(
            output_path=output_path,
            created=created,
            expected_asset_id=expected_asset_id,
            expected_version=expected_version,
            lib=lib,
            source=source,
            retained=retained,
            mapping=mapping,
        )
    finally:
        if temp_context is not None:
            temp_context.cleanup()


def create_authored(
    authored: dict[str, Any],
    *,
    library: Optional[KdnaLibrary] = None,
    source: str = "work-authoring",
    work_dir: Optional[str | Path] = None,
    mapping: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """Create one ``.kdna`` through the fixed native CLI, then install it."""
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
        except Exception as exc:  # noqa: BLE001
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

        manifest = authored.get("manifest") or {}
        return _install_created_file(
            output_path=output_path,
            created=created,
            expected_asset_id=_text(manifest.get("asset_id")),
            expected_version=_text(manifest.get("version")),
            lib=lib,
            source=source,
            retained=retained,
            mapping=mapping,
        )
    finally:
        if temp_context is not None:
            temp_context.cleanup()


def create_from_draft(
    draft: dict[str, Any],
    *,
    language: Optional[str] = None,
    library: Optional[KdnaLibrary] = None,
    asset_id: Optional[str] = None,
    author_name: Optional[str] = None,
    members: Optional[list[dict[str, Any]]] = None,
    choice: Optional[str] = None,
    now: Optional[str] = None,
    work_dir: Optional[str | Path] = None,
) -> dict[str, Any]:
    """Map a Studio draft or ``kdna.draft/1`` doc and create + install it."""
    if isinstance(draft, dict) and draft.get("format") == DRAFT_FORMAT:
        return create_from_kdna_draft(
            draft,
            library=library,
            work_dir=work_dir,
        )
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
    except Exception as exc:  # noqa: BLE001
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
