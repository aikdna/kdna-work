"""Model text for the supported plain-language exact-read profile.

The official CLI renders the author's statements. Work adds applicability and
source links from the same verified envelope. The caller still hashes and
verifies the entire normalized read independently of this model text.
"""

from __future__ import annotations

import json
import math
import re
from typing import Any, Optional

from .tools.kdna_native import render_exact_read_human


CORE_ANSWER_KINDS = frozenset({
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
})
EXTENDED_ANSWER_KINDS = frozenset({
    "prioritization",
    "comparison",
    "recommendation",
    "prescription",
    "explanation",
    "critique",
    "tradeoff",
    "boundary",
    "criterion",
})
SUPPORTED_ANSWER_KINDS = CORE_ANSWER_KINDS | EXTENDED_ANSWER_KINDS
SUPPORTED_JUDGMENT_FORMS = frozenset({"conclusion", "rule", "heuristic", "principle"})
DECLARATION_STATES = frozenset({"provided", "none", "unknown", "not_applicable"})
BOUNDARY_EFFECTS = frozenset({"limit", "exclude", "out_of_domain"})
ASSET_CAPABILITIES = frozenset({"asserted_answers", "result_forming_rules", "mixed"})
LIFECYCLE_STATUSES = frozenset({"active", "deprecated", "superseded", "withdrawn"})

_CONTENT_FIELDS = frozenset("""
    asset_capability asset_index catalog closure declarations expansion_handles
    missing provenance reading_order references relationships sections selected
""".split())
_RECORD_FIELDS = frozenset("activation id method_interpretation owner owner_judgment_id role target value".split())
_VALUE_FIELDS = {
    role: frozenset(fields.split()) for role, fields in {
        "actor": "affiliation description id kind name role",
        "asset_declaration": """
            access asset_id asset_type asset_uid attributions compatibility created_at creator declarations description
            domain domains encryption entitlement exceptions extensions format_version history judgment_version kernel
            keywords languages license lineage misuse provenance_mode reading_order representation_metadata runtime
            scope sections sources summary title updated_at version
        """,
        "boundary": "applies_to condition_refs declared_by effect exception_refs id name scope statement",
        "condition": "expression id name owner_ref",
        "exception": "applies_to boundary_ref condition_ref declared_by effect id name statement when",
        "judgment": """
            answer_kind answer_other answer_parts boundaries content_uses core_expression exceptions extensions
            focus form formation_rule id inputs keywords lifecycle material_refs method misuse parent_ref ports
            reading_order reason_refs result result_contract scope section_ref source_refs subject
        """,
        "material": "applies_to distinctions id kind name source_refs statement term",
        "method_component": "id material_refs method role statement",
        "misuse": "applies_to declared_by id kind name remediation severity statement",
        "reason": "component_refs id judgment_ref role statement",
        "relationship": "direction effect id kind name note operator participants statement",
        "result": "contract_ref result_type value",
        "result_contract": "allowed_result_types form id maximum minimum shape",
        "shared_declaration": "applies_to id kind name subject value",
        "source": "author description digest id identity kind name note published_at publisher retrieved_at role uri url version",
        "source_use": "id role source_ref target_kind target_ref",
    }.items()
}
_AUDIT_EDGE_ROLES = {"mandatory_support", "optional_expansion"}
_TEXT_CONTRACT = {"kind": "scalar", "scalar_type": "text"}
_SCALAR_TYPES = frozenset({"text", "number", "boolean", "null"})
_MAX_SEMANTIC_DEPTH = 8
CITATION_BOUNDARY_FOOTER = (
    "\n\nCitation boundary / 引用守则\n"
    "- 仅本块已加载正文的判断（注明判断名/ID）可列为“本轮实际采纳的判断依据”。\n"
    "- 目录/列表中未加载正文的标题或ID严禁混入“实际用到的判断”；若提及须单列为“仅见目录、未加载正文（未作为本轮依据）”。\n"
    "- Cite ONLY full-body judgments above (by ID) as applied; NEVER mix catalog-only titles/IDs into applied"
    "—list separately as catalog-only, body not loaded (not basis)."
)


class UnsupportedHumanRead(ValueError):
    """A read whose applicable meaning needs the full Work format."""


def _require(valid: Any) -> None:
    if not valid:
        raise UnsupportedHumanRead


def _fields(value: Any, keys: str | frozenset[str]) -> bool:
    allowed = keys.split() if isinstance(keys, str) else keys
    return isinstance(value, dict) and value.keys() <= set(allowed)


def _compact(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _text(value: Any) -> str:
    _require(isinstance(value, str) and value.strip())
    return value


def _stable_prose(text: str) -> str:
    return re.sub(r"\s+", "", text)


def _validate_term_ref(value: Any) -> str:
    _require(_fields(value, "term vocabulary"))
    term = _text(value.get("term"))
    if "vocabulary" in value:
        _text(value["vocabulary"])
    return term


def _format_semantic_value(value: Any, *, depth: int = 0) -> str:
    _require(depth <= _MAX_SEMANTIC_DEPTH and isinstance(value, dict))
    kind = value.get("kind")
    if kind == "text":
        _require(_fields(value, "kind value") and isinstance(value.get("value"), str))
        return value["value"]
    if kind == "number":
        num = value.get("value")
        _require(_fields(value, "kind value") and isinstance(num, (int, float))
                 and type(num) is not bool and math.isfinite(num))
        return str(num)
    if kind == "boolean":
        _require(_fields(value, "kind value") and type(value.get("value")) is bool)
        return "true" if value["value"] else "false"
    if kind == "null":
        _require(_fields(value, "kind value") and value.get("value") is None)
        return "null"
    if kind == "list":
        items = value.get("items")
        _require(_fields(value, "kind items") and isinstance(items, list))
        return "[" + ", ".join(_format_semantic_value(item, depth=depth + 1) for item in items) + "]"
    if kind == "record":
        fields = value.get("fields")
        _require(_fields(value, "kind fields") and isinstance(fields, list))
        seen: set[str] = set()
        parts: list[str] = []
        for field in fields:
            _require(_fields(field, "name value"))
            name = _text(field.get("name"))
            _require(name not in seen)
            seen.add(name)
            parts.append(f"{name}={_format_semantic_value(field.get('value'), depth=depth + 1)}")
        return "{" + ", ".join(parts) + "}"
    raise UnsupportedHumanRead


def _describe_result_shape(shape: Any, *, depth: int = 0) -> str:
    _require(depth <= _MAX_SEMANTIC_DEPTH and isinstance(shape, dict))
    kind = shape.get("kind")
    if kind == "scalar":
        scalar_type = shape.get("scalar_type")
        _require(_fields(shape, "kind scalar_type") and scalar_type in _SCALAR_TYPES)
        return f"scalar:{scalar_type}"
    if kind == "list":
        _require(_fields(shape, "kind item_shape"))
        return f"list<{_describe_result_shape(shape.get('item_shape'), depth=depth + 1)}>"
    if kind == "record":
        fields = shape.get("fields")
        _require(_fields(shape, "kind fields") and isinstance(fields, list))
        seen: set[str] = set()
        parts: list[str] = []
        for field in fields:
            _require(_fields(field, "name required shape") and type(field.get("required")) is bool)
            name = _text(field.get("name"))
            _require(name not in seen)
            seen.add(name)
            opt = "" if field["required"] else "?"
            parts.append(f"{name}{opt}:{_describe_result_shape(field.get('shape'), depth=depth + 1)}")
        return "record{" + ", ".join(parts) + "}"
    raise UnsupportedHumanRead


def _validate_other_definition(value: Any) -> tuple[str, str, str]:
    _require(_fields(value, "name definition exclusion_reason"))
    return _text(value.get("name")), _text(value.get("definition")), _text(value.get("exclusion_reason"))


def _scope_notes(scope: dict[str, Any], label: str, notes: list[str], must_render: list[str]) -> None:
    _require(_fields(scope, "statement dimensions"))
    if "statement" in scope and scope["statement"] is not None:
        must_render.append(_text(scope["statement"]))
    dimensions = scope.get("dimensions")
    if dimensions is not None:
        _require(isinstance(dimensions, list))
        rendered_dims: list[str] = []
        for dim in dimensions:
            _require(_fields(dim, "name value"))
            rendered_dims.append(f"{_text(dim.get('name'))}={_format_semantic_value(dim.get('value'))}")
        if rendered_dims:
            notes.append(f"- {label} scope dimensions — " + ", ".join(rendered_dims))


def _applies(value: dict[str, Any]) -> str:
    if value == {"kind": "asset"}:
        return "the asset"
    _require(_fields(value, "kind judgment_refs") and value["kind"] == "judgments"
             and isinstance(value["judgment_refs"], list) and value["judgment_refs"])
    return ", ".join(map(_text, value["judgment_refs"]))


def _records(content: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    _require(_fields(content, _CONTENT_FIELDS) and content["missing"] == [])
    _require(content["asset_capability"] in ASSET_CAPABILITIES)
    roles = {role: [] for role in _VALUE_FIELDS}
    by_id = {}
    for row in content["closure"]:
        role = row["role"]
        _require(_fields(row, _RECORD_FIELDS) and role in roles)
        _require(_fields(row["value"], _VALUE_FIELDS[role]))
        _require("activation" not in row or role == "boundary")
        _require("method_interpretation" not in row or role == "judgment")
        _require(isinstance(row["id"], str) and row["id"] not in by_id)
        by_id[row["id"]] = row
        roles[role].append(row)
    provenance = content["provenance"]
    _require(_fields(provenance, "confirmation declarations evidence_ref verifier_id"))
    _require(provenance["confirmation"] in ("not_evaluated", "claimed_unverified")
             and provenance.get("evidence_ref") is None and provenance.get("verifier_id") is None)
    for declared in content["declarations"] + provenance["declarations"]:
        _require(by_id.get(declared["id"]) == declared)
    for edge in content["references"]:
        _require(_fields(edge, "id mandatory role source_node target_node")
                 and type(edge["mandatory"]) is bool and edge["role"] in _AUDIT_EDGE_ROLES
                 and edge["mandatory"] == (edge["role"] == "mandatory_support"))
        if edge["mandatory"]:
            _require(edge["role"] == "mandatory_support" and edge["source_node"] in by_id
                     and edge["target_node"] in by_id)
    _require(len(roles["asset_declaration"]) == 1)
    _require(content["relationships"] == [row["value"] for row in roles["relationship"]])
    full = set()
    for row in roles["judgment"]:
        judgment_id = _text(row["value"]["id"])
        _require(row["target"] == {"kind": "judgment", "id": judgment_id} and judgment_id not in full)
        full.add(judgment_id)
    _require(set(content["selected"]["judgment_ids"]) <= full)
    return roles


def _navigation_titles(extension: dict[str, Any]) -> list[str]:
    _require(_fields(extension, "critical definition id value")
             and extension["definition"] == "kdna.reading-sections/1" and extension["critical"] is False)
    value = extension["value"]
    fields = value.get("fields", [])
    _require(_fields(value, "kind fields") and value["kind"] == "record"
             and all(_fields(field, "name value") for field in fields))
    parts = {field["name"]: field["value"] for field in fields}
    _require(len(parts) == len(fields) and _fields(parts, "semantic_inheritance note sections")
             and parts["semantic_inheritance"] == {"kind": "text", "value": "none"})
    note, sections = parts["note"], parts["sections"]
    _require(_fields(note, "kind value") and note["kind"] == "text")
    _require(_fields(sections, "kind items") and sections["kind"] == "list")
    titles = [_text(note["value"])]
    for item in sections["items"]:
        _require(_fields(item, "kind fields") and item["kind"] == "record")
        section = {field["name"]: field["value"] for field in item["fields"]}
        _require(len(section) == len(item["fields"]) and _fields(section, "id number title range judgment_ids"))
        _require(_fields(section["title"], "kind value") and section["title"]["kind"] == "text")
        titles.append(_text(section["title"]["value"]))
    return titles


def _format_lineage_note(lineage: Any) -> Optional[str]:
    if not isinstance(lineage, dict) or not lineage:
        return None
    parts: list[str] = []
    for key in ("kind", "relation", "derived_from", "forked_from", "supersedes", "parent", "previous_version", "statement", "note"):
        val = lineage.get(key)
        if not val:
            continue
        if isinstance(val, str) and val.strip():
            parts.append(f"{key}={val.strip()}")
        elif isinstance(val, dict):
            ref = val.get("asset_id") or val.get("id") or val.get("asset_uid") or ""
            ver = val.get("version") or ""
            if ref:
                parts.append(f"{key}={ref}@{ver}" if ver else f"{key}={ref}")
            else:
                parts.append(f"{key}={_compact(val)}")
        elif isinstance(val, list):
            rendered: list[str] = []
            for item in val:
                if isinstance(item, str) and item.strip():
                    rendered.append(item.strip())
                elif isinstance(item, dict):
                    ref = item.get("asset_id") or item.get("id") or ""
                    ver = item.get("version") or ""
                    if ref:
                        rendered.append(f"{ref}@{ver}" if ver else str(ref))
            if rendered:
                parts.append(f"{key}=[{', '.join(rendered)}]")
    if not parts:
        return None
    return "- Asset lineage — " + "; ".join(parts)


def _format_noncritical_extension(extension: dict[str, Any]) -> str:
    _require(_fields(extension, "critical definition id value") and extension.get("critical") is False)
    if extension.get("definition") == "kdna.reading-sections/1":
        return "- Chapter titles and navigation only — " + " · ".join(_navigation_titles(extension))
    definition = _text(extension.get("definition"))
    ext_id = str(extension.get("id") or "").strip()
    label = f"{definition} ({ext_id})" if ext_id else definition
    val = extension.get("value")
    if isinstance(val, dict) and val.get("kind") in ("text", "number", "boolean", "null", "list", "record"):
        try:
            return f"- Extension {label} — {_format_semantic_value(val)}"
        except UnsupportedHumanRead:
            pass
    return f"- Extension {label} — {_compact(val)}"


def _asset_notes(
    asset: dict[str, Any],
    roles: dict[str, list[dict[str, Any]]],
    notes: list[str],
    must_render: list[str],
) -> None:
    _require(asset.get("access", "public") in ("public", "licensed"))
    declarations = asset["declarations"]
    _require(isinstance(declarations, dict) and {"boundaries", "highest_question"} >= set() and _fields(
        declarations, "boundaries exceptions highest_question misuse sources"
    ))
    for name, field in declarations.items():
        _require(_fields(field, "state value") and field["state"] in DECLARATION_STATES)
        state = field["state"]
        if state == "provided":
            if name == "highest_question":
                must_render.append(_text(field.get("value")))
            elif name == "boundaries":
                if "value" in field:
                    boundary_values = [row["value"] for row in roles["boundary"]]
                    declared_boundaries = field["value"]
                    _require(isinstance(declared_boundaries, list) and declared_boundaries
                             and all(item in boundary_values for item in declared_boundaries))
                # Canonical IR (IRBoundaryDeclarationOverview) carries state-only
                # {"state": "provided"} with no "value" key; asset boundary records
                # live in closure[role == "boundary"] and are rendered by _guardrails.
        else:
            _require(field.get("value") is None)
            if state != "none":
                notes.append(f"- Asset {name} — author declares {state}.")
    if asset.get("scope"):
        _scope_notes(asset["scope"], "Asset", notes, must_render)
    for field in ("summary", "description"):
        if asset.get(field):
            notes.append(f"- Asset {field} — {_text(asset[field])}")
    if asset.get("keywords"):
        notes.append("- Author keywords — " + ", ".join(map(_text, asset["keywords"])))
    if asset.get("history"):
        history = asset["history"]
        if isinstance(history, dict):
            _require(_fields(history, "changes coverage entries note revisions statement version_notes"))
            if history.get("statement"):
                notes.append(f"- Asset history note (background) — {_text(history['statement'])}")
            elif history.get("note"):
                notes.append(f"- Asset history note (background) — {_text(history['note'])}")
            revisions = history.get("revisions") or history.get("entries") or history.get("changes")
            if isinstance(revisions, list) and revisions:
                rev_parts: list[str] = []
                for rev in revisions[:6]:
                    if isinstance(rev, str) and rev.strip():
                        rev_parts.append(rev.strip())
                    elif isinstance(rev, dict):
                        rv = str(rev.get("version") or rev.get("at") or "").strip()
                        rs = str(rev.get("summary") or rev.get("statement") or rev.get("note") or "").strip()
                        if rv and rs:
                            rev_parts.append(f"{rv}: {rs}")
                        elif rs or rv:
                            rev_parts.append(rs or rv)
                if rev_parts:
                    notes.append("- Asset revision history — " + "; ".join(rev_parts))
        elif isinstance(history, str) and history.strip():
            notes.append(f"- Asset history note (background) — {history.strip()}")
    if asset.get("lineage"):
        lineage_note = _format_lineage_note(asset["lineage"])
        if lineage_note:
            notes.append(lineage_note)
    if asset.get("sections"):
        sections = asset["sections"]
        if isinstance(sections, list):
            sec_titles = [
                str(s.get("title") or s.get("name") or s.get("id") or "").strip()
                for s in sections
                if isinstance(s, dict) and str(s.get("title") or s.get("name") or s.get("id") or "").strip()
            ]
            if sec_titles:
                notes.append("- Asset sections — " + " · ".join(sec_titles))
    if asset.get("reading_order"):
        order = asset["reading_order"]
        if isinstance(order, list):
            order_items = [str(x).strip() for x in order if isinstance(x, str) and x.strip()]
            if order_items:
                notes.append("- Reading order — " + " → ".join(order_items[:20]))
    if asset.get("kernel"):
        kernel = asset["kernel"]
        _require(_fields(kernel, "purpose foundation_refs"))
        _require(_fields(kernel["purpose"], "kind statement"))
        if kernel["purpose"].get("statement"):
            notes.append(f"- Author's purpose — {_text(kernel['purpose']['statement'])}")
    if asset.get("creator"):
        _require(_fields(asset["creator"], "affiliation description id kind name role"))
        notes.append(f"- Asset creator — {_text(asset['creator']['name'])} ({asset['creator']['id']}).")
    if asset.get("attributions"):
        attributions = asset["attributions"]
        _require(_fields(attributions, "state value") and attributions["state"] in DECLARATION_STATES)
        if attributions["state"] == "provided":
            items = attributions.get("value")
            _require(isinstance(items, list) and items)
            for attribution in items:
                _require(_fields(attribution, "actor_ids role statement"))
                notes.append(f"- Author attribution ({attribution['role']}) — {_text(attribution['statement'])}")
        else:
            _require(attributions.get("value") is None)
            if attributions["state"] != "none":
                notes.append(f"- Asset attributions — author declares {attributions['state']}.")
    for extension in asset.get("extensions", []):
        notes.append(_format_noncritical_extension(extension))


def _guardrails(roles: dict[str, list[dict[str, Any]]], notes: list[str]) -> None:
    conditions = {row["value"]["id"]: row["value"] for row in roles["condition"]}
    boundaries = {row["value"]["id"]: row for row in roles["boundary"]}
    exceptions = {row["value"]["id"]: row["value"] for row in roles["exception"]}
    _require(len(conditions) == len(roles["condition"]) and len(boundaries) == len(roles["boundary"])
             and len(exceptions) == len(roles["exception"]))
    effect_labels = {
        "limit": "Limit",
        "exclude": "Exclude boundary",
        "out_of_domain": "Out-of-domain boundary",
    }
    for row in roles["boundary"]:
        v = row["value"]
        activation = row.get("activation")
        effect = v["effect"]
        _require(effect in BOUNDARY_EFFECTS)
        active = ""
        if activation is not None and activation != {"kind": "always"}:
            _require(_fields(activation, "kind exception_ref") and activation["kind"] == "exception")
            ref = activation["exception_ref"]
            _require(_fields(ref, "kind id") and ref["kind"] == "exception" and ref["id"] in exceptions)
            active = f" during {ref['id']}"
        _require(all(ref in exceptions for ref in v["exception_refs"]))
        label = effect_labels[effect]
        notes.append(f"- {label} {v['id']}{active}, applies to {_applies(v['applies_to'])} — {_text(v['statement'])}")
    for key, v in conditions.items():
        owner = v["owner_ref"]
        _require(_fields(owner, "kind id") and owner["kind"] in ("asset", "judgment", "boundary", "exception"))
        _require(_fields(v["expression"], "kind statement") and v["expression"]["kind"] in ("authored", "interpreted"))
        notes.append(f"- Condition {key} for {owner['kind']} {owner['id']} — {_text(v['expression']['statement'])}")
    for key, v in exceptions.items():
        when, effect = v["when"], v["effect"]
        _require(_fields(when, "kind id") and when["kind"] == "condition" and when["id"] in conditions)
        replaced = boundaries[v["boundary_ref"]]["value"]
        _require(key in replaced["exception_refs"])
        trigger = conditions[when["id"]]["expression"]["statement"]
        if effect.get("kind") == "replace_limit":
            _require(_fields(effect, "kind replacement"))
            replacement = effect["replacement"]
            resulting = boundaries[replacement["id"]]
            _require(replacement == resulting["value"]
                     and resulting["activation"] == {"kind": "exception", "exception_ref": {"kind": "exception", "id": key}})
            notes.append(f"- Exception {key}, applies to {_applies(v['applies_to'])}. "
                         f"When {when['id']} ({trigger}), replace {v['boundary_ref']} with "
                         f"{replacement['id']} ({_text(replacement['statement'])}). {_text(v['statement'])}")
        elif effect.get("kind") == "waive":
            _require(_fields(effect, "kind"))
            notes.append(f"- Exception {key}, applies to {_applies(v['applies_to'])}. "
                         f"When {when['id']} ({trigger}), waive {v['boundary_ref']}. {_text(v['statement'])}")
        else:
            raise UnsupportedHumanRead
    for row in roles["misuse"]:
        v = row["value"]
        owner = row["owner_judgment_id"] or row["owner"]["kind"]
        notes.append(f"- Misuse {v['id']} for {owner} — {_text(v['statement'])}")


def _source_notes(roles: dict[str, list[dict[str, Any]]], notes: list[str]) -> None:
    sources = {row["value"]["id"]: row["value"] for row in roles["source"]}
    materials = {row["value"]["id"]: row["value"] for row in roles["material"]}
    judgments = {row["value"]["id"]: row["value"] for row in roles["judgment"]}
    _require(len(sources) == len(roles["source"]) and len(materials) == len(roles["material"]))
    for key, v in sources.items():
        details = [v[field] for field in ("name", "version", "kind", "uri", "url", "digest", "note") if v.get(field)]
        notes.append(f"- Source {key} — " + " · ".join([_text(v["identity"]), *map(_text, details)]))
    for key, v in materials.items():
        refs = v.get("source_refs") or []
        _require(isinstance(refs, list) and all(ref in sources for ref in refs))
        details = f" (sources {', '.join(refs)})" if refs else ""
        label = v.get("name") or v.get("term") or key
        line = (
            f"- Material {key} ({_text(v['kind'])}), applies to {_applies(v['applies_to'])}{details} — "
            f"{_text(label)}. {_text(v['statement'])}"
        )
        distinctions = v.get("distinctions")
        if distinctions:
            _require(isinstance(distinctions, list))
            dist_texts = [_text(item) for item in distinctions]
            line += " Distinctions: " + "; ".join(dist_texts)
        notes.append(line)
    links: dict[tuple[str, str, str], list[str]] = {}
    for row in roles["source_use"]:
        v = row["value"]
        targets = {"judgment": judgments, "material": materials}
        _require(v["source_ref"] in sources and v["target_ref"] in targets.get(v["target_kind"], {}))
        group = links.setdefault((v["target_kind"], v["target_ref"], _text(v["role"])), [])
        _require(v["source_ref"] not in group)
        group.append(v["source_ref"])
    for (kind, target, role), refs in links.items():
        notes.append(f"- Source links for {kind} {target} ({role}) — {', '.join(refs)}.")


def _method_notes(
    roles: dict[str, list[dict[str, Any]]], references: list[dict[str, Any]], notes: list[str],
) -> None:
    components = {row["value"]["id"]: row for row in roles["method_component"]}
    materials = {row["value"]["id"]: row for row in roles["material"]}
    judgment_ids = {row["value"]["id"] for row in roles["judgment"]}
    _require(len(components) == len(roles["method_component"]))
    steps: dict[str, tuple[str, str, str]] = {}
    expected = set()
    for row in roles["judgment"]:
        j = row["value"]
        judgment_id = j["id"]
        method = j["method"]
        _require(_fields(method["method"], "term vocabulary"))
        method_term = _text(method["method"]["term"])
        other = method.get("other")
        if other is not None:
            _require(method_term == "other" and _fields(other, "name definition exclusion_reason"))
            details = [_text(other["name"]), _text(other["definition"])]
            if "exclusion_reason" in other:
                details.append(_text(other["exclusion_reason"]))
            notes.append(f"- {judgment_id} method declaration — " + " · ".join(details))
        judgment_materials = j["material_refs"]
        _require(isinstance(judgment_materials, list) and all(ref in materials for ref in judgment_materials))
        if judgment_materials:
            notes.append(f"- {judgment_id} judgment materials — {', '.join(judgment_materials)}.")
        for number, component in enumerate(method["components"], 1):
            ref = _text(component["id"])
            record = components[ref]
            _require(ref not in steps and record["owner_judgment_id"] == judgment_id
                     and record["target"] == {"kind": "component", "id": ref}
                     and record["value"] == component and component["method"] == method["method"])
            label = f"{number} ({_text(component['role'])})"
            steps[ref] = (judgment_id, label, record["id"])
            material_refs = component["material_refs"]
            _require(isinstance(material_refs, list))
            material_ids = []
            for material in material_refs:
                _require(_fields(material, "kind id") and material["kind"] == "material"
                         and material["id"] in materials and material["id"] not in material_ids)
                material_ids.append(material["id"])
                expected.add((record["id"], materials[material["id"]]["id"]))
            if material_ids:
                notes.append(f"- {judgment_id} method step {label} uses material — {', '.join(material_ids)}.")
    _require(steps.keys() == components.keys())
    for row in roles["reason"]:
        reason = row["value"]
        judgment_id = reason["judgment_ref"]
        refs = reason["component_refs"]
        _require(judgment_id in judgment_ids and isinstance(refs, list) and len(refs) == len(set(refs)))
        labels = []
        for ref in refs:
            owner, label, record_id = steps[ref]
            _require(owner == judgment_id)
            labels.append(label)
            expected.add((row["id"], record_id))
        scope = ", method " + ", ".join(f"step {label}" for label in labels) if labels else ""
        notes.append(f"- Reason ({_text(reason['role'])}) for {judgment_id}{scope} — {_text(reason['statement'])}")

    component_nodes = {row["id"] for row in components.values()}
    material_nodes = {row["id"] for row in materials.values()}
    reason_nodes = {row["id"] for row in roles["reason"]}
    observed = set()
    for edge in references:
        source, target = edge["source_node"], edge["target_node"]
        if (source in reason_nodes and target in component_nodes
                or source in component_nodes and target in material_nodes):
            link = (source, target)
            _require(edge["mandatory"] and link not in observed)
            observed.add(link)
    _require(expected == observed)


def _shared_declaration_notes(roles: dict[str, list[dict[str, Any]]], notes: list[str]) -> None:
    for row in roles["shared_declaration"]:
        v = row["value"]
        _require(_fields(v["subject"], "actor_ids statement"))
        applies_text = _applies(v["applies_to"])
        scope_part = "" if v["applies_to"] == {"kind": "asset"} else f", applies to {applies_text}"
        kind = v["kind"]
        value = v.get("value")
        name_part = f" [{_text(v['name'])}]" if v.get("name") else ""
        detail = ""
        if kind in ("worldview", "value_order"):
            if value is not None:
                _require(isinstance(value, list) and len(value) > 0)
                detail = " · " + " > ".join(map(_text, value)) if kind == "value_order" else " · " + "; ".join(map(_text, value))
        elif kind == "role":
            _require(_fields(value, "acts_as does_not_act_as responsibility") and len(value) > 0)
            role_parts: list[str] = []
            for role_field, decl in value.items():
                _require(_fields(decl, "state value") and decl["state"] in DECLARATION_STATES)
                if decl["state"] == "provided":
                    if role_field == "does_not_act_as":
                        _require(isinstance(decl["value"], list) and decl["value"])
                        role_parts.append(f"{role_field}: {', '.join(map(_text, decl['value']))}")
                    else:
                        role_parts.append(f"{role_field}: {_text(decl['value'])}")
                else:
                    _require(decl.get("value") is None)
                    role_parts.append(f"{role_field}: {decl['state']}")
            detail = " · " + "; ".join(role_parts)
        else:
            raise UnsupportedHumanRead
        notes.append(f"- Shared declaration {v['id']}{name_part} ({kind}{scope_part}) — {_text(v['subject']['statement'])}{detail}")


def _supplements(content: dict[str, Any], roles: dict[str, list[dict[str, Any]]]) -> tuple[list[str], list[str]]:
    asset = roles["asset_declaration"][0]["value"]
    notes = [f"- Source confirmation — {content['provenance']['confirmation']}."]
    must_render = [_text(asset["title"])]
    _asset_notes(asset, roles, notes, must_render)
    for row in roles["judgment"]:
        j = row["value"]
        key = _text(j["id"])
        form = j["form"]
        answer_kind = j["answer_kind"]
        _require(form in SUPPORTED_JUDGMENT_FORMS and answer_kind in SUPPORTED_ANSWER_KINDS)
        _require(not any(j.get(k) for k in ("extensions", "ports", "inputs", "parent_ref")))
        core = j["core_expression"]
        core_kind = core.get("kind")
        if core_kind == "authored":
            _require(_fields(core, "kind qualification_refs statement"))
            must_render.append(_text(core["statement"]))
        elif core_kind == "result_text":
            _require(form == "conclusion" and _fields(core, "kind qualification_refs"))
        else:
            raise UnsupportedHumanRead
        _require(_fields(j["subject"], "actor_ids statement"))
        _require(_fields(j["method"], "bindings components method other") and not j["method"]["bindings"])
        interpreted = row.get("method_interpretation", {})
        _require(_fields(interpreted, "component_interpretations declaration declaration_presence")
                 and (not interpreted.get("declaration") or interpreted["declaration"] == j["method"]))
        _require(all(c["status"] == "undeclared" and c.get("body") is None and c.get("authored_content") is None
                     for c in interpreted.get("component_interpretations", [])))
        must_render.append(_text(j["focus"]))
        if j.get("scope"):
            _scope_notes(j["scope"], key, notes, must_render)
        must_render.extend(_text(part["statement"]) for part in j["method"]["components"])
        notes.append(f"- {key} ({form}, {answer_kind}) — subject {_text(j['subject']['statement'])}")
        if core.get("qualification_refs"):
            notes.append(f"- {key} qualifications — {_compact(core['qualification_refs'])}")
        if "answer_other" in j and j["answer_other"] is not None:
            _require(answer_kind == "other")
            ao_name, ao_def, ao_excl = _validate_other_definition(j["answer_other"])
            notes.append(f"- {key} answer_other ({ao_name}) — {ao_def} · {ao_excl}")
        if "answer_parts" in j and j["answer_parts"] is not None:
            _require(answer_kind == "composite")
            parts = j["answer_parts"]
            _require(isinstance(parts, list) and len(parts) >= 2)
            part_labels: list[str] = []
            for part in parts:
                _require(_fields(part, "id kind output_field other"))
                part_kind = part.get("kind")
                _require(part_kind in SUPPORTED_ANSWER_KINDS and part_kind != "composite")
                part_id = _text(part.get("id"))
                output_field = _text(part.get("output_field"))
                if part_kind == "other":
                    p_name, p_def, p_excl = _validate_other_definition(part.get("other"))
                    part_labels.append(f"{part_id}({output_field}: other/{p_name} — {p_def} · {p_excl})")
                else:
                    _require("other" not in part)
                    part_labels.append(f"{part_id}({output_field}: {part_kind})")
            notes.append(f"- {key} composite answer parts — " + "; ".join(part_labels))
        if "lifecycle" in j and j["lifecycle"] is not None:
            lc = j["lifecycle"]
            _require(_fields(lc, "status superseded_by statement")
                     and lc.get("status") in LIFECYCLE_STATUSES
                     and isinstance(lc.get("superseded_by"), list))
            superseded = _compact(lc["superseded_by"]) if lc["superseded_by"] else ""
            suffix = f" (superseded_by {superseded})" if superseded else ""
            notes.append(f"- {key} lifecycle ({lc['status']}){suffix} — {_text(lc['statement'])}")
        if form == "rule":
            _require("result" not in j)
            rule = j["formation_rule"]
            _require(_fields(rule, "condition_refs output_contract_ref statement"))
            must_render.append(_text(rule["statement"]))
            if rule["condition_refs"]:
                notes.append(f"- {key} rule conditions — {_compact(rule['condition_refs'])}")
        elif form in ("heuristic", "principle"):
            if "formation_rule" in j and j["formation_rule"] is not None:
                rule = j["formation_rule"]
                _require(_fields(rule, "condition_refs output_contract_ref statement"))
                must_render.append(_text(rule["statement"]))
                if rule["condition_refs"]:
                    notes.append(f"- {key} {form} conditions — {_compact(rule['condition_refs'])}")
        else:
            _require("formation_rule" not in j)
        for use in j["content_uses"]:
            _require(_fields(use, "role statement target") and _fields(use["target"], "kind id"))
            notes.append(f"- {key} {use['role']} {use['target']['kind']} {use['target']['id']} — {_text(use['statement'])}")
        for field, role in (("exceptions", "exception"), ("boundaries", "boundary"), ("misuse", "misuse")):
            if field not in j:
                continue
            state = j[field]
            _require(_fields(state, "state value") and state["state"] in DECLARATION_STATES)
            if state["state"] == "none":
                _require(not state.get("value"))
                notes.append(f"- {key} — author declares no {field}.")
            elif state["state"] in ("unknown", "not_applicable"):
                _require(state.get("value") is None)
                notes.append(f"- {key} — author declares {field} {state['state']}.")
            else:
                values = [r["value"] for r in roles[role] if r["owner_judgment_id"] == key]
                if "value" in state:
                    _require(state.get("value") and all(v in values for v in state["value"]))
                else:
                    _require(bool(values))
    for row in roles["result_contract"]:
        v = row["value"]
        is_default_text = (
            v["shape"] == _TEXT_CONTRACT
            and v["minimum"] == v["maximum"] == 1
            and v["allowed_result_types"] == [{"term": "text", "vocabulary": "core"}]
            and v["form"] == {"term": "scalar", "vocabulary": "core"}
        )
        if not is_default_text:
            form_term = _validate_term_ref(v["form"])
            shape_desc = _describe_result_shape(v["shape"])
            minimum = v["minimum"]
            maximum = v["maximum"]
            _require(isinstance(minimum, int) and type(minimum) is not bool and minimum >= 0)
            _require(maximum is None or (isinstance(maximum, int) and type(maximum) is not bool and maximum >= minimum))
            allowed_types = v["allowed_result_types"]
            _require(isinstance(allowed_types, list) and len(allowed_types) > 0)
            type_terms = [_validate_term_ref(item) for item in allowed_types]
            bound = f"{minimum}..{'*' if maximum is None else maximum}"
            notes.append(
                f"- Result contract {_text(v['id'])} ({form_term}, {shape_desc}, "
                f"types {', '.join(type_terms)}, count {bound})."
            )
    for row in roles["result"]:
        res = row["value"]
        v = res["value"]
        result_type = _validate_term_ref(res["result_type"])
        if isinstance(v, dict) and v.get("kind") == "text":
            _require(_fields(v, "kind value"))
            must_render.append(_text(v["value"]))
        else:
            formatted = _format_semantic_value(v)
            owner_id = row.get("owner_judgment_id") or (row.get("target") or {}).get("id") or row["id"]
            notes.append(f"- Result for {owner_id} ({result_type}) — {formatted}")
    _method_notes(roles, content["references"], notes)
    _shared_declaration_notes(roles, notes)
    for row in roles["relationship"]:
        v = row["value"]
        for field in ("effect", "kind", "operator"):
            _require(_fields(v[field], "term vocabulary"))
            _text(v[field]["term"])
        _require(all(_fields(p, "judgment_ref role") and _fields(p["role"], "term vocabulary") and _text(p["role"]["term"])
                     for p in v["participants"]))
        participants = ", ".join(f"{p['role']['term']} {p['judgment_ref']}" for p in v["participants"])
        notes.append(f"- Relation {v['id']} — {v['kind']['term']}, {v['direction']}, "
                     f"{v['operator']['term']}, {v['effect']['term']}; {participants}.")
        must_render.append(_text(v["statement"]))
    full = {row["value"]["id"] for row in roles["judgment"]}
    for ref in sorted({part["judgment_ref"] for relation in content["relationships"]
                       for part in relation["participants"]} - full):
        notes.append(f"- Relation endpoint {ref} is a reference only. Its judgment text is outside this read.")
    _guardrails(roles, notes)
    _source_notes(roles, notes)
    return notes, must_render


def _render_verified_body(content: dict[str, Any], roles: dict[str, list[dict[str, Any]]]) -> str:
    """Deterministic lossless body renderer for verified envelopes when CLI human output is unavailable."""
    asset = roles["asset_declaration"][0]["value"]
    selected_ids = list(content["selected"]["judgment_ids"])
    selected_set = set(selected_ids)
    results_by_judgment: dict[str, dict[str, Any]] = {}
    for row in roles["result"]:
        target_id = row.get("owner_judgment_id") or (row.get("target") or {}).get("id")
        if isinstance(target_id, str):
            results_by_judgment[target_id] = row["value"]

    lines = [
        "Read: ready [view body]",
        f"Asset: {asset['title']} ({asset.get('asset_id', '')} {asset.get('version', '')})".strip(),
    ]
    highest = asset["declarations"].get("highest_question", {})
    if highest.get("state") == "provided" and highest.get("value"):
        lines.append(f"Highest question: {highest['value']}")
    if asset.get("scope") and asset["scope"].get("statement"):
        lines.append(f"Asset scope: {asset['scope']['statement']}")
    lines.append("Selected judgments: " + ", ".join(selected_ids))

    for row in roles["judgment"]:
        j = row["value"]
        jid = j["id"]
        tag = "selected" if jid in selected_set else "related"
        lines.append("")
        lines.append(f"[{tag}] {jid} ({j['form']} / {j['answer_kind']})")
        lines.append(f"Focus: {j['focus']}")
        if j.get("scope") and j["scope"].get("statement"):
            lines.append(f"Scope: {j['scope']['statement']}")
        core = j["core_expression"]
        if core.get("kind") == "authored":
            lines.append(f"Statement: {core['statement']}")
        if j.get("formation_rule"):
            lines.append(f"Formation rule: {j['formation_rule']['statement']}")
        res = results_by_judgment.get(jid) or j.get("result")
        if isinstance(res, dict) and isinstance(res.get("value"), dict):
            if res["value"].get("kind") == "text":
                lines.append(f"Result: {res['value']['value']}")
            else:
                lines.append(f"Result: {_format_semantic_value(res['value'])}")
        method_term = j["method"]["method"]["term"]
        lines.append(f"Method ({method_term}):")
        for idx, comp in enumerate(j["method"]["components"], 1):
            lines.append(f"  {idx}. {comp['role']}: {comp['statement']}")

    if roles["relationship"]:
        lines.append("")
        lines.append("Relationships:")
        for row in roles["relationship"]:
            rel = row["value"]
            lines.append(f"- {rel['id']}: {rel['statement']}")

    return "\n".join(lines)


_RETAINED_HANDLE_RE = re.compile(r"\[retained-handle:[^\]]+\]")


def _strip_per_read_handles(text: str, content: dict[str, Any]) -> str:
    """Replace opaque per-read retained handle IDs so human blocks stay deterministic across turns."""
    out = _RETAINED_HANDLE_RE.sub("[retained-handle:omitted]", text)
    for item in content.get("expansion_handles") or ():
        if isinstance(item, dict):
            hid = item.get("handle_id")
            if isinstance(hid, str) and hid:
                out = out.replace(hid, "omitted")
    return out


def render_human_text(envelope: dict[str, Any]) -> str | None:
    """Return deterministic human text, or leave the binding on its complete representation."""
    try:
        content = envelope["content"]
        _require(envelope.get("mode") == "exact_selection" and not envelope.get("diagnostics"))
        roles = _records(content)
        notes, must_render = _supplements(content, roles)
        text = render_exact_read_human(envelope)
        if text is None:
            text = _render_verified_body(content, roles)
        else:
            text = _strip_per_read_handles(text, content)
        _require(text)
        visible = _stable_prose(text)
        _require(all(_stable_prose(statement) in visible for statement in must_render))
        rendered = text + "\n\nApplicability and sources\n" + "\n".join(notes) + CITATION_BOUNDARY_FOOTER
        _require("<task-judgment-context>" not in rendered and "</task-judgment-context>" not in rendered)
        return rendered
    except (UnsupportedHumanRead, KeyError, TypeError, AttributeError):
        return None
