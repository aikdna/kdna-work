"""F2b-1 — Work Studio draft → native authoring contract → real ``.kdna``.

The mapping tests do not need the CLI. The create/install tests run the fixed
native CLI and write only into pytest's temporary directories; they
never touch ``~/kdna-library`` or a user-visible output file.
"""

from __future__ import annotations

import base64
import copy
import hashlib
import json
import os
from pathlib import Path
from typing import Any

import pytest

from coworker.tools import kdna_native
from coworker.tools.kdna_authoring import (
    AuthoringError,
    authoring_from_draft,
    create_authored,
    create_from_draft,
)
from coworker.tools.kdna_library import KdnaLibrary
from coworker.tools.kdna_revision import revise_from_draft

REAL_CLI = os.environ.get(kdna_native.ENV_CLI_JS)
requires_cli = pytest.mark.skipif(
    not REAL_CLI,
    reason="authoring create tests require COWORKER_KDNA_CLI_JS",
)
NOW = "2026-10-19T00:00:00Z"
LATER = "2026-10-19T00:00:01Z"


def _draft(**overrides):
    draft = {
        "id": "draft-1",
        "title": "培训复盘判断",
        "summary": "用于复盘培训筹备的判断。",
        "domain": "工作",
        "relation": "mine",
        "stage": "draft",
        "version": "0.1",
        "updated": "刚刚",
        "author": "当前创建",
        "source": "手动创建",
        "issues": [
            {
                "id": "opening",
                "question": "筹备会先确认什么？",
                "judgment": "先确认日期和讲师，再确认预算。",
                "why": "日期和讲师决定其余安排。",
                "conditions": "仅适用于内部培训。",
                "source": "用户草稿",
            }
        ],
        "changes": [],
    }
    draft.update(overrides)
    return draft


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _code(draft, **kwargs) -> str:
    kwargs.setdefault("language", "zh")
    try:
        authoring_from_draft(draft, **kwargs)
    except AuthoringError as exc:
        return exc.code
    raise AssertionError("mapping unexpectedly succeeded")


# --------------------------------------------------------------------------- #
# Mapping (no CLI)
# --------------------------------------------------------------------------- #


def test_mapping_uses_only_real_draft_fields():
    mapped = authoring_from_draft(
        _draft(),
        language="zh",
        author_name="张三",
        now=NOW,
    )
    authored = mapped["authored"]
    assert set(authored) == {"manifest", "payload", "members"}
    manifest, payload = authored["manifest"], authored["payload"]

    # The number appears in all four places the authoring reference requires.
    version = "0.1.0"
    assert manifest["version"] == version
    assert manifest["judgment_version"] == version
    assert payload["asset"]["asset_version"] == version
    assert payload["asset"]["judgment_version"] == version
    assert manifest["asset_type"] == "domain"
    assert manifest["languages"] == ["zh"]
    assert manifest["created_at"] == manifest["updated_at"] == NOW

    judgment = payload["judgments"][0]
    assert judgment["id"] == "opening"
    assert judgment["focus"] == "筹备会先确认什么？"
    assert judgment["subject"]["statement"] == "用于复盘培训筹备的判断。"
    assert judgment["scope"]["statement"] == "仅适用于内部培训。"
    assert judgment["form"] == "conclusion"
    assert judgment["answer_kind"] == "preference"
    assert judgment["core_expression"]["statement"] == "先确认日期和讲师，再确认预算。"
    assert judgment["result"]["value"]["value"] == "先确认日期和讲师，再确认预算。"
    assert "formation_rule" not in judgment
    assert payload["asset_capability"] == "asserted_answers"

    # A method term was never stated: encode other + all three explicit roles,
    # with the author's real "why" becoming the basis component.
    method = judgment["method"]
    assert method["method"]["term"] == "other"
    assert set(method["other"]) == {"name", "definition", "exclusion_reason"}
    assert [item["role"] for item in method["components"]] == [
        "method_description",
        "basis",
        "relation",
    ]
    assert method["components"][1]["statement"] == "日期和讲师决定其余安排。"
    assert all(item["method"]["term"] == "other" for item in method["components"])

    # The author actor is only present because the caller named one; the
    # Studio's display label and free-text source note are not turned into
    # structured KDNA identities or source references. The author is declared
    # as creator, not silently asserted to be the judgment's subject.
    author = {"id": "actor:work:author-1d841bc0", "kind": "person", "name": "张三"}
    assert payload["actors"] == [author]
    assert manifest["creator"] == author
    assert judgment["subject"]["actor_ids"] == []
    assert payload["sources"] == []
    assert payload["materials"] == []
    assert authored["members"] == []
    notes = mapped["mapping"]["notes"]
    assert "method:other (absence encoding; no method term was stated)" in notes
    assert "source_note:issue.source is free text and is not mapped to structured KDNA sources" in notes


def test_mapping_without_author_claims_no_actor():
    mapped = authoring_from_draft(_draft(), language="zh", now=NOW)
    payload = mapped["authored"]["payload"]
    assert payload["actors"] == []
    assert "creator" not in mapped["authored"]["manifest"]
    assert payload["judgments"][0]["subject"]["actor_ids"] == []


PASTED_MATERIAL = "周报先写结果，再补背景；事故未经核验时先写核验状态。每项行动注明责任人。"

REPLACEMENT_LIMIT = {
    "trigger": "周五临时停业。",
    "limit": "周报须在周五17:00前提交。",
    "replacement": "周报可在下一个工作日17:00前提交。",
}


def _material_draft():
    draft = _draft(title="周报写作判断", summary="团队周报的写作顺序和适用范围。")
    digest = "sha256:" + hashlib.sha256(PASTED_MATERIAL.encode("utf-8")).hexdigest()
    draft["material_source"] = {"title": "周报材料", "content": PASTED_MATERIAL}
    draft["issues"][0].update({
        "question": "周报先写什么？",
        "judgment": "先写已确认的结果，再补一句背景。",
        "why": "",
        "conditions": "适用：撰写每周进展。\n不适用于：尚未核验的事故。",
        "form": "rule",
        "material_source_digest": digest,
    })
    return draft, digest


def test_mapping_keeps_the_confirmed_pasted_source_bound_to_the_adopted_judgment():
    draft, digest = _material_draft()
    authored = authoring_from_draft(draft, language="zh", now=NOW, allow_material_exceptions=True)["authored"]
    payload = authored["payload"]
    assert len(payload["sources"]) == 1
    source = payload["sources"][0]
    assert source["digest"] == digest and "周报材料" in source["identity"]
    assert len(payload["source_uses"]) == 1
    assert payload["source_uses"][0] == {
        "id": "source-use:paste:1", "role": "support", "source_ref": source["id"],
        "target_kind": "judgment", "target_ref": "opening",
    }
    assert payload["judgments"][0]["scope"]["statement"] == draft["issues"][0]["conditions"]
    assert payload["judgments"][0]["exceptions"] == {"state": "unknown", "value": None}
    assert PASTED_MATERIAL not in json.dumps(authored, ensure_ascii=False)


def test_mapping_refuses_a_pasted_source_changed_after_extraction():
    draft, _ = _material_draft()
    draft["material_source"]["content"] += "后加内容。"
    assert _code(draft) == "KDNA_AUTHORING_MATERIAL_SOURCE_MISMATCH"


def test_mapping_requires_all_fields_for_an_explicit_replacement_limit():
    draft, _ = _material_draft()
    draft["issues"][0]["replacement_limit"] = {"trigger": "周五临时停业。"}
    result = create_from_draft(draft, language="zh", now=NOW)
    assert result["code"] == "KDNA_AUTHORING_REPLACEMENT_LIMIT_INVALID"


def test_shared_mapper_keeps_material_declarations_disabled_without_public_opt_in():
    draft, _ = _material_draft()
    draft["issues"][0]["replacement_limit"] = REPLACEMENT_LIMIT
    payload = authoring_from_draft(draft, language="zh", now=NOW)["authored"]["payload"]
    assert payload["judgments"][0]["exceptions"] == {"state": "none", "value": None}
    assert payload["conditions"] == [] and payload["actors"] == []


@requires_cli
@pytest.mark.parametrize("attach_on_revision", [False, True])
def test_real_pasted_material_replacement_limit_in_exact_read_and_revision(tmp_path, attach_on_revision):
    draft, digest = _material_draft()
    issue = draft["issues"][0]
    issue["conditions"] = "适用于每周进展，含周五临时停业的情况。"
    library = KdnaLibrary(tmp_path / "library")
    if attach_on_revision:
        # Material-based assets from the preceding release had a formal `none`.
        legacy = authoring_from_draft(draft, language="zh", now=NOW)["authored"]
        created = create_authored(legacy, library=library)
    else:
        issue["replacement_limit"] = REPLACEMENT_LIMIT
        created = create_from_draft(draft, language="zh", library=library, now=NOW)
    assert created["ok"] is True, created
    asset_id, old_version = created["asset_id"], created["version"]
    original = library.root / created["entry"]["file"]
    original_digest = _sha(original)

    def read_limit(version, state="provided"):
        exact = library.native_read(asset_id, version, "exact_selection", selection={
            "asset_id": asset_id, "asset_version": version, "judgment_ids": [issue["id"]],
        })
        assert exact["ok"] is True and exact["status"] == "ready", exact
        nodes = exact["envelope"]["content"]["closure"]
        judgment = next(node["value"] for node in nodes if node["role"] == "judgment")
        assert judgment["scope"]["statement"] == issue["conditions"]
        assert judgment["exceptions"]["state"] == state
        assert next(node["value"] for node in nodes if node["role"] == "source")["digest"] == digest
        if state == "none":
            assert not any(node["role"] in {"condition", "exception", "boundary"} for node in nodes)
            return None
        condition = next(node["value"] for node in nodes if node["role"] == "condition")
        declared = next(node["value"] for node in nodes if node["role"] == "exception")
        boundaries = [node["value"] for node in nodes if node["role"] == "boundary"]
        ordinary = next(node for node in boundaries if node["id"] == declared["boundary_ref"])
        replacement = declared["effect"]["replacement"]
        assert condition["expression"] == {"kind": "interpreted", "statement": REPLACEMENT_LIMIT["trigger"]}
        assert condition["owner_ref"]["id"] == declared["id"] and declared["when"]["id"] == condition["id"]
        assert ordinary["statement"] == REPLACEMENT_LIMIT["limit"]
        assert ordinary["exception_refs"] == [declared["id"]]
        assert declared["effect"]["kind"] == "replace_limit" and replacement in boundaries
        assert replacement["statement"] == REPLACEMENT_LIMIT["replacement"]
        return condition, declared, boundaries

    original_state = "none" if attach_on_revision else "provided"
    original_limit = read_limit(old_version, original_state)
    revision = copy.deepcopy(draft)
    del revision["material_source"]
    revision["version"] = "0.1.1"
    revision["issues"][0]["replacement_limit"] = REPLACEMENT_LIMIT
    if not attach_on_revision:
        revision["issues"][0]["judgment"] = "先写已核验的结果，再补背景。"
    revised = revise_from_draft(
        revision, asset_id=asset_id, base_version=old_version,
        language="zh", library=library, now=LATER,
    )
    assert revised["ok"] is True, revised
    assert _sha(original) == original_digest
    revised_limit = read_limit(revised["version"])
    if not attach_on_revision:
        assert revised_limit == original_limit
    else:
        revision["version"] = "0.1.2"
        revision["issues"][0]["replacement_limit"] = {**REPLACEMENT_LIMIT, "replacement": "无限期延期。"}
        conflict = revise_from_draft(
            revision, asset_id=asset_id, base_version=revised["version"],
            language="zh", library=library, now=LATER,
        )
        assert conflict["code"] == "KDNA_AUTHORING_REPLACEMENT_LIMIT_CONFLICT"
        assert len(library.assets()) == 2
        assert read_limit(revised["version"]) == revised_limit
        assert read_limit(old_version, original_state) == original_limit


@requires_cli
@pytest.mark.parametrize("foreign_owner", [False, True])
def test_amending_known_replacement_preserves_the_source_and_other_boundaries(tmp_path, foreign_owner):
    draft, _ = _material_draft()
    issue = draft["issues"][0]
    issue["replacement_limit"] = REPLACEMENT_LIMIT
    payload = authoring_from_draft(draft, language="zh", now=NOW, allow_material_exceptions=True)["authored"]
    original = payload["payload"]
    rule = original["judgments"][0]
    independent_actor = {"id": "actor:independent", "kind": "anonymous"}
    original["actors"].append(independent_actor)
    independent = {"id": "boundary:independent", "effect": "limit", "statement": "单独记录出处。",
                   "declared_by": independent_actor["id"], "applies_to": {"kind": "judgments", "judgment_refs": [issue["id"]]},
                   "exception_refs": []}
    rule["boundaries"]["value"].insert(0, independent)
    if foreign_owner:
        rule["boundaries"]["value"][1]["declared_by"] = independent_actor["id"]
    library = KdnaLibrary(tmp_path / "library")
    created = create_authored(payload, library=library)
    assert created["ok"], created
    source = library.root / created["entry"]["file"]
    digest = _sha(source)

    revised_draft = copy.deepcopy(draft)
    del revised_draft["material_source"]
    revised_draft["version"] = "0.1.1"
    revised_draft["replacement_limit_edits"] = [issue["id"]]
    replacement = "周报可在下一个工作日16:00前提交。"
    revised_draft["issues"][0]["replacement_limit"] = {**REPLACEMENT_LIMIT, "replacement": replacement}
    revised = revise_from_draft(revised_draft, asset_id=created["asset_id"], base_version=created["version"],
                               library=library, language="zh", now=LATER)
    assert _sha(source) == digest
    if foreign_owner:
        assert revised["code"] == "KDNA_AUTHORING_REPLACEMENT_LIMIT_CONFLICT"
        assert len(library.assets()) == 1
        del revised_draft["replacement_limit_edits"]
        del revised_draft["issues"][0]["replacement_limit"]
        revised_draft["title"] += "（重命名）"
        metadata_only = revise_from_draft(revised_draft, asset_id=created["asset_id"], base_version=created["version"],
                                          library=library, language="zh", now=LATER)
        assert metadata_only["ok"], metadata_only
        foreign = library.entry(created["asset_id"], metadata_only["version"])["entry"]
        reopened = kdna_native.source_open(str(library.root / foreign["file"]), foreign["asset_sha256"])
        assert reopened["ok"], reopened
        assert reopened["result"]["edits"]["payload"]["judgments"] == original["judgments"]
        assert _sha(source) == digest
        return

    assert revised["ok"], revised
    snapshot = library.entry(created["asset_id"], revised["version"])["entry"]
    opened = kdna_native.source_open(str(library.root / snapshot["file"]), snapshot["asset_sha256"])
    assert opened["ok"], opened
    expected = copy.deepcopy(original)
    expected["asset"].update(asset_version=revised["version"], judgment_version=revised["version"])
    expected_exception = expected["judgments"][0]["exceptions"]["value"][0]
    expected_exception["statement"] = expected_exception["effect"]["replacement"]["statement"] = replacement
    assert opened["result"]["edits"]["payload"] == expected


@requires_cli
def test_real_pasted_material_save_and_exact_revision_keep_sources(tmp_path):
    draft, digest = _material_draft()
    library = KdnaLibrary(tmp_path / "library")
    created = create_from_draft(draft, language="zh", library=library, now=NOW)
    assert created["ok"] is True, created
    asset_id, old_version = created["asset_id"], created["version"]
    old_file = library.root / created["entry"]["file"]
    old_digest = _sha(old_file)

    revised_draft = copy.deepcopy(draft)
    del revised_draft["material_source"]
    revised_draft["version"] = "0.1.1"
    revised_draft["issues"][0]["judgment"] = "已确认结果先写，再用一句话介绍原因。"
    revised = revise_from_draft(
        revised_draft, asset_id=asset_id, base_version=old_version, language="zh",
        library=library, note="只改规则措辞。", now=LATER,
    )
    assert revised["ok"] is True, revised
    assert _sha(old_file) == old_digest

    reopened = KdnaLibrary(tmp_path / "library")
    for version, statement in [(old_version, draft["issues"][0]["judgment"]),
                               (revised["version"], revised_draft["issues"][0]["judgment"])]:
        read = reopened.native_read(asset_id, version, "catalog")
        assert read["ok"] is True, read
        assert [entry["judgment_id"] for entry in read["catalog"]] == ["opening"]
        exact = reopened.native_read(asset_id, version, "exact_selection", selection={
            "asset_id": asset_id, "asset_version": version, "judgment_ids": ["opening"],
        })
        assert exact["ok"] is True and exact["status"] == "ready", exact
        closure = exact["envelope"]["content"]["closure"]
        judgment = next(node["value"] for node in closure if node["role"] == "judgment")
        source = next(node["value"] for node in closure if node["role"] == "source")
        link = next(node["value"] for node in closure if node["role"] == "source_use")
        assert judgment["core_expression"]["statement"] == statement
        assert "尚未核验的事故" in judgment["scope"]["statement"]
        assert source["digest"] == digest and "周报材料" in source["identity"]
        assert link["source_ref"] == source["id"] and link["target_ref"] == "opening"
        serialized = json.dumps(closure, ensure_ascii=False)
        assert "每项行动注明责任人" not in serialized and PASTED_MATERIAL not in serialized


def test_mapping_example_type_explicit_id_and_english_absence():
    mapped = authoring_from_draft(
        _draft(example=True, relation="research"),
        language="en",
        asset_id="asset:custom-coordinate",
        now=NOW,
    )
    manifest = mapped["authored"]["manifest"]
    assert manifest["asset_type"] == "sample"
    assert manifest["asset_id"] == "asset:custom-coordinate"
    assert manifest["asset_uid"] == "uid:work:custom-coordinate"
    assert mapped["authored"]["payload"]["profile_version"] == "0.5.1"
    method = mapped["authored"]["payload"]["judgments"][0]["method"]
    assert method["other"]["name"] == "Method not stated"
    assert method["components"][0]["statement"] == "The draft does not state the method."
    assert "relation:research" in mapped["mapping"]["notes"]


def test_mapping_rule_mixed_and_uncertain():
    rule = authoring_from_draft(
        _draft(
            issues=[
                {
                    "id": "r1",
                    "question": "什么情况先停？",
                    "judgment": "出现安全风险时先停。",
                    "why": "安全优先。",
                    "conditions": "现场作业。",
                    "form": "rule",
                }
            ]
        ),
        language="zh",
        now=NOW,
    )
    rule_judgment = rule["authored"]["payload"]["judgments"][0]
    assert rule_judgment["form"] == "rule"
    assert rule_judgment["answer_kind"] == "guidance"
    assert "result" not in rule_judgment
    assert rule_judgment["formation_rule"]["statement"] == "出现安全风险时先停。"
    assert rule["authored"]["payload"]["asset_capability"] == "result_forming_rules"

    mixed = authoring_from_draft(
        _draft(
            issues=[
                {
                    "id": "r1",
                    "question": "什么情况先停？",
                    "judgment": "出现安全风险时先停。",
                    "why": "",
                    "conditions": "",
                    "form": "rule",
                },
                {
                    "id": "c1",
                    "question": "预算怎么排？",
                    "judgment": "先保障安全投入。",
                    "why": "",
                    "conditions": "",
                    "form": "conclusion",
                },
            ]
        ),
        language="zh",
        now=NOW,
    )
    assert mixed["authored"]["payload"]["asset_capability"] == "mixed"

    uncertain = authoring_from_draft(
        _draft(),
        language="zh",
        choice="uncertain",
        now=NOW,
    )
    uncertain_judgment = uncertain["authored"]["payload"]["judgments"][0]
    assert uncertain_judgment["answer_kind"] == "other"
    assert set(uncertain_judgment["answer_other"]) == {
        "name",
        "definition",
        "exclusion_reason",
    }
    assert uncertain_judgment["answer_other"]["name"] == "作者尚未决定"
    assert uncertain_judgment["result"]["value"]["value"] == "先确认日期和讲师，再确认预算。"


def test_mapping_blocks_missing_and_unmappable_fields():
    assert _code(_draft(title=""), language="zh") == "KDNA_AUTHORING_TITLE_REQUIRED"
    assert _code(_draft(version="v0.1"), language="zh") == "KDNA_AUTHORING_VERSION_INVALID"
    assert _code(_draft(issues=[]), language="zh") == "KDNA_AUTHORING_JUDGMENT_REQUIRED"
    assert _code(_draft(relation="collected"), language="zh") == "KDNA_AUTHORING_RELATION_COLLECTED"
    broken_issue = _draft()
    broken_issue["issues"][0]["judgment"] = ""
    assert _code(broken_issue, language="zh") == "KDNA_AUTHORING_JUDGMENT_INVALID"
    bad_form = _draft()
    bad_form["issues"][0]["form"] = "guess"
    assert _code(bad_form, language="zh") == "KDNA_AUTHORING_FORM_INVALID"
    other_without_definition = _draft()
    other_without_definition["issues"][0]["answer_kind"] = "other"
    assert (
        _code(other_without_definition, language="zh")
        == "KDNA_AUTHORING_ANSWER_OTHER_REQUIRED"
    )
    stated_method = _draft()
    stated_method["issues"][0]["method_term"] = "feeling"
    mapped_feeling = authoring_from_draft(stated_method, language="zh", now=NOW)
    feeling_method = mapped_feeling["authored"]["payload"]["judgments"][0]["method"]
    assert feeling_method["method"]["term"] == "feeling"
    assert feeling_method["components"][0]["role"] == "personal_preference"

    bad_method = _draft()
    bad_method["issues"][0]["method_term"] = "invented_method"
    assert _code(bad_method, language="zh") == "KDNA_AUTHORING_METHOD_INVALID"

    bad_asset_type = _draft(asset_type="soul")
    assert _code(bad_asset_type, language="zh") == "KDNA_AUTHORING_ASSET_TYPE_INVALID"
    duplicate_ids = _draft()
    duplicate_ids["issues"].append(dict(duplicate_ids["issues"][0]))
    assert (
        _code(duplicate_ids, language="zh")
        == "KDNA_AUTHORING_JUDGMENT_ID_DUPLICATE"
    )
    assert (
        _code(_draft(), language="zh", members=["not-an-object"])
        == "KDNA_AUTHORING_MEMBERS_INVALID"
    )
    try:
        authoring_from_draft(_draft(), language="")
    except AuthoringError as exc:
        assert exc.code == "KDNA_AUTHORING_LANGUAGE_REQUIRED"
    else:
        raise AssertionError("mapping unexpectedly accepted an empty language")


def test_mapping_passes_members_through_without_mutating_input():
    members = [
        {
            "name": "notes.txt",
            "type": "file",
            "mode": 420,
            "bytes_base64": base64.b64encode(b"hello").decode(),
        }
    ]
    before = copy.deepcopy(members)
    mapped = authoring_from_draft(_draft(), language="zh", members=members, now=NOW)
    assert mapped["authored"]["members"] == members
    assert members == before
    assert "members:1" in mapped["mapping"]["notes"]


# --------------------------------------------------------------------------- #
# Real create + install
# --------------------------------------------------------------------------- #


@requires_cli
def test_real_create_installs_reads_and_preserves_draft(tmp_path):
    draft = _draft()
    before = copy.deepcopy(draft)
    library = KdnaLibrary(tmp_path / "library")
    work = tmp_path / "work"

    result = create_from_draft(
        draft,
        language="zh",
        author_name="张三",
        library=library,
        work_dir=work,
        now=NOW,
    )
    assert result["ok"] is True, result
    assert draft == before

    assert result["asset_id"] == "asset:work:draft-1"
    assert result["version"] == "0.1.0"
    entry = result["entry"]
    assert entry["asset_id"] == "asset:work:draft-1"
    assert entry["version"] == "0.1.0"
    assert entry["source"] == "work-authoring"
    assert entry["asset_sha256"] == "sha256:" + result["created"]["sha256"]
    assert result["created"]["status"] == "saved"
    assert result["created"]["retained"] is True

    library_file = library.root / entry["file"]
    assert library_file.is_file()
    assert _sha(library_file) == result["created"]["sha256"]
    assert _sha(work / "created.kdna") == result["created"]["sha256"]
    assert result["created"]["evidence"]["output"]["A"] == entry["asset_sha256"]
    assert result["created"]["evidence"]["creation_accepted"] is False
    assert result["created"]["evidence"]["adoption"] == "not_observed"

    authored = json.loads((work / "authored-input.json").read_text(encoding="utf-8"))
    assert set(authored) == {"manifest", "payload", "members"}
    assert authored["payload"]["judgments"][0]["method"]["method"]["term"] == "other"
    assert authored["payload"]["actors"][0]["name"] == "张三"
    assert authored["manifest"]["creator"]["name"] == "张三"

    catalog = library.native_read("asset:work:draft-1", "0.1.0", "catalog")
    assert catalog["ok"] is True, catalog
    assert catalog["status"] == "catalog_only"
    assert [row["judgment_id"] for row in catalog["catalog"]] == ["opening"]

    exact = library.native_read(
        "asset:work:draft-1",
        "0.1.0",
        "exact_selection",
        selection={
            "asset_id": "asset:work:draft-1",
            "asset_version": "0.1.0",
            "judgment_ids": ["opening"],
        },
    )
    assert exact["ok"] is True, exact
    assert exact["status"] == "ready"
    closure = exact["envelope"]["content"]["closure"]
    result_nodes = [
        node
        for node in closure
        if node.get("role") == "result" and node.get("target", {}).get("id") == "opening"
    ]
    assert result_nodes
    assert result_nodes[0]["value"]["value"]["value"] == "先确认日期和讲师，再确认预算。"
    assert library.assets()[0]["read_status"] == "ready"


@requires_cli
def test_real_create_rule_and_mixed_assets(tmp_path):
    draft = _draft(
        id="draft-2",
        title="规则与结论",
        summary="规则与结论混合。",
        version="1.2",
        issues=[
            {
                "id": "r1",
                "question": "什么情况先停？",
                "judgment": "出现安全风险时先停。",
                "why": "安全优先。",
                "conditions": "现场作业。",
                "form": "rule",
            },
            {
                "id": "c1",
                "question": "预算怎么排？",
                "judgment": "先保障安全投入。",
                "why": "风险成本更高。",
                "conditions": "",
                "form": "conclusion",
            },
        ],
    )
    library = KdnaLibrary(tmp_path / "library")
    result = create_from_draft(
        draft,
        language="zh",
        library=library,
        work_dir=tmp_path / "work",
        now=NOW,
    )
    assert result["ok"] is True, result
    assert result["version"] == "1.2.0"
    assert result["mapping"]["asset_capability"] == "mixed"

    catalog = library.native_read("asset:work:draft-2", "1.2.0", "catalog")
    assert catalog["ok"] is True, catalog
    assert [row["judgment_id"] for row in catalog["catalog"]] == ["r1", "c1"]

    for judgment_id in ("r1", "c1"):
        exact = library.native_read(
            "asset:work:draft-2",
            "1.2.0",
            "exact_selection",
            selection={
                "asset_id": "asset:work:draft-2",
                "asset_version": "1.2.0",
                "judgment_ids": [judgment_id],
            },
        )
        assert exact["ok"] is True, exact
        assert exact["status"] == "ready"


@requires_cli
def test_real_create_undecided_judgment(tmp_path):
    library = KdnaLibrary(tmp_path / "library")
    result = create_from_draft(
        _draft(id="draft-3", version="1"),
        language="zh",
        library=library,
        work_dir=tmp_path / "work",
        choice="uncertain",
        now=NOW,
    )
    assert result["ok"] is True, result
    assert result["version"] == "1.0.0"
    exact = library.native_read(
        "asset:work:draft-3",
        "1.0.0",
        "exact_selection",
        selection={
            "asset_id": "asset:work:draft-3",
            "asset_version": "1.0.0",
            "judgment_ids": ["opening"],
        },
    )
    assert exact["ok"] is True, exact
    assert exact["status"] == "ready"


@requires_cli
def test_create_never_overwrites_an_existing_target(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    existing = work / "created.kdna"
    existing.write_bytes(b"existing-bytes")
    library = KdnaLibrary(tmp_path / "library")

    result = create_from_draft(
        _draft(),
        language="zh",
        library=library,
        work_dir=work,
        now=NOW,
    )
    assert result["ok"] is False
    assert result["code"] == "KDNA_AUTHORING_OUTPUT_EXISTS"
    assert existing.read_bytes() == b"existing-bytes"
    assert library.assets() == []


@requires_cli
@pytest.mark.parametrize(
    ("label", "mutate", "expected"),
    [
        (
            "missing-summary",
            lambda authored: authored["manifest"].pop("summary"),
            "SOURCE_INPUT_INVALID",
        ),
        (
            "illegal-asset-type",
            lambda authored: authored["manifest"].__setitem__("asset_type", "personal"),
            "SOURCE_INPUT_INVALID",
        ),
        (
            "empty-method-components",
            lambda authored: authored["payload"]["judgments"][0]["method"].__setitem__(
                "components", []
            ),
            "READ_CORE_INVALID",
        ),
        (
            "conclusion-without-result",
            lambda authored: authored["payload"]["judgments"][0].pop("result"),
            "READ_CORE_INVALID",
        ),
    ],
)
def test_cli_rejections_leave_no_library_entry(tmp_path, label, mutate, expected):
    authored = authoring_from_draft(_draft(), language="zh", now=NOW)["authored"]
    mutate(authored)
    library = KdnaLibrary(tmp_path / "library")
    work = tmp_path / "work"

    result = create_authored(authored, library=library, work_dir=work)
    assert result["ok"] is False, (label, result)
    assert result["code"] == "KDNA_AUTHORING_CREATE_FAILED"
    create = result["detail"]["create"]["result"]
    observed = (create.get("diagnostic") or {}).get("code") or (
        create.get("core") or {}
    ).get("reason")
    assert observed == expected, (label, create)
    assert not (work / "created.kdna").exists()
    assert library.assets() == []
    assert not library.index_path.exists()


@requires_cli
def test_version_collision_does_not_change_the_library(tmp_path):
    library = KdnaLibrary(tmp_path / "library")
    first = create_from_draft(
        _draft(),
        language="zh",
        library=library,
        work_dir=tmp_path / "first",
        now=NOW,
    )
    assert first["ok"] is True, first
    first_sha = first["entry"]["asset_sha256"]

    second = create_from_draft(
        _draft(title="同名不同内容"),
        language="zh",
        library=library,
        work_dir=tmp_path / "second",
        now=LATER,
    )
    assert second["ok"] is False
    assert second["code"] == "KDNA_AUTHORING_INSTALL_FAILED"
    assert "version collision" in second["detail"]["install"]["error"]
    assert len(library.assets()) == 1
    assert library.assets()[0]["asset_sha256"] == first_sha
    assert not (tmp_path / "second" / "created.kdna").exists()


class _MismatchLibrary:
    """A fake installer whose entry never describes the created file."""

    def __init__(self, rollback_ok: bool = True):
        self.rollback_ok = rollback_ok
        self.removed: list[tuple[str, str]] = []
        self.installed: list[dict[str, Any]] = []

    def install(self, asset_path, source="local", **kwargs):
        entry = {
            "asset_id": "asset:work:draft-1",
            "version": "0.1.0",
            "asset_sha256": "sha256:" + "0" * 64,
            "file": "assets/fake.kdna",
        }
        self.installed.append(entry)
        return {"ok": True, "entry": entry}

    def uninstall(self, asset_id, version=None):
        self.removed.append((asset_id, version))
        if self.rollback_ok:
            return {
                "ok": True,
                "removed": {"asset_id": asset_id, "version": version},
            }
        return {"ok": False, "error": "rollback failed"}


@requires_cli
def test_mismatched_library_entry_is_rolled_back(tmp_path):
    authored = authoring_from_draft(_draft(), language="zh", now=NOW)["authored"]
    library = _MismatchLibrary(rollback_ok=True)
    work = tmp_path / "work"

    result = create_authored(authored, library=library, work_dir=work)
    assert result["ok"] is False
    assert result["code"] == "KDNA_AUTHORING_INSTALL_MISMATCH"
    assert result["installed_partial"] is False
    assert result["rollback"]["ok"] is True
    assert library.removed == [("asset:work:draft-1", "0.1.0")]
    assert not (work / "created.kdna").exists()
    assert result["detail"]["created_sha256"].startswith("sha256:")
    assert result["detail"]["entry_sha256"] == "sha256:" + "0" * 64


@requires_cli
def test_failed_rollback_exposes_installed_partial(tmp_path):
    authored = authoring_from_draft(_draft(), language="zh", now=NOW)["authored"]
    library = _MismatchLibrary(rollback_ok=False)
    work = tmp_path / "work"

    result = create_authored(authored, library=library, work_dir=work)
    assert result["ok"] is False
    assert result["code"] == "KDNA_AUTHORING_INSTALL_PARTIAL"
    assert result["installed_partial"] is True
    assert result["entry"]["asset_id"] == "asset:work:draft-1"
    assert result["entry"]["version"] == "0.1.0"
    assert result["rollback"]["ok"] is False
    assert library.removed == [("asset:work:draft-1", "0.1.0")]
    assert not (work / "created.kdna").exists()


@requires_cli
def test_created_asset_survives_cold_library_reopen(tmp_path):
    library = KdnaLibrary(tmp_path / "library")
    created = create_from_draft(
        _draft(),
        language="zh",
        library=library,
        work_dir=tmp_path / "work",
        now=NOW,
    )
    assert created["ok"] is True, created

    reopened = KdnaLibrary(tmp_path / "library")
    entries = reopened.assets()
    assert len(entries) == 1
    assert entries[0]["asset_id"] == "asset:work:draft-1"
    assert entries[0]["version"] == "0.1.0"
    catalog = reopened.native_read("asset:work:draft-1", "0.1.0", "catalog")
    assert catalog["ok"] is True, catalog
    assert catalog["status"] == "catalog_only"
    exact = reopened.native_read(
        "asset:work:draft-1",
        "0.1.0",
        "exact_selection",
        selection={
            "asset_id": "asset:work:draft-1",
            "asset_version": "0.1.0",
            "judgment_ids": ["opening"],
        },
    )
    assert exact["ok"] is True, exact
    assert exact["status"] == "ready"


@requires_cli
def test_non_empty_members_are_refused_by_the_current_cli_without_leftovers(tmp_path):
    """The mapping passes members through, but this CLI build refuses them.

    0.43.2 returned ``status == "source_failed"`` with
    ``SOURCE_CAPABILITY_UNAVAILABLE`` at the input stage for a canonical member;
    0.49.0+ with RFC-0024 Tier-1 default compression rejects the same
    capability-unavailable error with ``status == "rejected"`` and
    ``KDNA_COMPRESSION_UNSUPPORTED`` (``core_rfc0024_capability_unavailable``).
    In both cases the failure is recorded as a boundary, not hidden: no output
    and no library entry remain. This test should be updated when the CLI admits
    attachment bytes.
    """
    library = KdnaLibrary(tmp_path / "library")
    result = create_from_draft(
        _draft(),
        language="zh",
        library=library,
        work_dir=tmp_path / "work",
        members=[
            {
                "name": "notes.txt",
                "type": "file",
                "mode": 420,
                "bytes_base64": base64.b64encode(b"hello").decode(),
            }
        ],
        now=NOW,
    )
    assert result["ok"] is False
    assert result["code"] == "KDNA_AUTHORING_CREATE_FAILED"
    create_detail = result["detail"]["create"]
    if create_detail["status"] == "source_failed":
        assert (
            create_detail["result"]["diagnostic"]["code"]
            == "SOURCE_CAPABILITY_UNAVAILABLE"
        )
    else:
        assert create_detail["status"] == "rejected"
        assert create_detail["result"]["code"] == "KDNA_COMPRESSION_UNSUPPORTED"
        assert (
            create_detail["result"]["diagnostic"]["reason"]
            == "core_rfc0024_capability_unavailable"
        )
    assert not (tmp_path / "work" / "created.kdna").exists()
    assert library.assets() == []


# --------------------------------------------------------------------------- #
# REST surface
# --------------------------------------------------------------------------- #


@requires_cli
def test_author_create_route_uses_the_library_singleton(tmp_path, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from coworker.server.library_routes import register_library_routes

    monkeypatch.setenv("COWORKER_LIBRARY_DIR", str(tmp_path / "library"))
    app = FastAPI()
    register_library_routes(app, None)
    client = TestClient(app)

    response = client.post(
        "/v1/library/author-create",
        json={"draft": _draft(), "language": "zh"},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True, body
    assert body["asset_id"] == "asset:work:draft-1"
    assert body["version"] == "0.1.0"
    assert (tmp_path / "library" / body["file"]).is_file()

    missing = client.post("/v1/library/author-create", json={"language": "zh"})
    assert missing.status_code == 200
    assert missing.json()["code"] == "KDNA_AUTHORING_DRAFT_INVALID"


@requires_cli
def test_real_create_lossless_full_060_fields_and_kdna_draft_compile(tmp_path):
    """Lossless authoring: real method, boundaries, exceptions, misuse, keywords/domain,
    sections, relationships, sources/source_refs, lineage, and direct kdna.draft/1 compile."""
    from coworker.tools.kdna_authoring import (
        MIN_LOADER_VERSION,
        build_kdna_draft,
        create_from_kdna_draft,
    )

    assert MIN_LOADER_VERSION == kdna_native.CORE_VERSION
    assert MIN_LOADER_VERSION != "0.36.0"

    rich_draft = _draft(
        id="rich-review",
        title="工程评审标准",
        summary="面向代码与设计评审的判断体系。",
        domain="软件工程",
        keywords=["代码评审", "测试"],
        highest_question="提交合并前必须跨过哪些硬门槛？",
        boundaries="不适用于一次性原型脚本。",
        exceptions=[
            {
                "when": "线上紧急止血补丁且已登记事后补测单",
                "then": "replace_boundary",
                "replace_boundary": "允许先合并止血，但必须在24小时内补齐回归测试。",
            }
        ],
        misuse=["不要把形式审查当作质量验收。"],
        worldview=["可验证性优先于个人自信。"],
        value_order=["正确性", "可维护性", "交付速度"],
        sources=[
            {"id": "src:postmortem-2026", "name": "事故复盘库", "identity": "2026 Q1 生产事故复盘集"}
        ],
        lineage=[
            {
                "source_asset_id": "asset:work:legacy-review",
                "source_version": "0.9.0",
                "relationship": "derived_from",
            }
        ],
        sections=[
            {"id": "sec:gates", "title": "合并门槛", "judgments": ["j:tests", "j:rollback"]},
        ],
        relationships=[
            {
                "kind": "support",
                "from": "j:rollback",
                "to": "j:tests",
                "statement": "可回滚前提与回归测试互为安全网。",
            }
        ],
        issues=[
            {
                "id": "j:tests",
                "question": "行为改动是否必须附带自动化测试？",
                "judgment": "任何修复缺陷或改变行为的提交都必须附带可复现测试。",
                "conditions": "常规功能与缺陷修复提交。",
                "boundaries": "纯文档错字修订可不新增单测。",
                "exceptions": [
                    {
                        "when": "仅调整日志措辞且不影响控制流",
                        "then": "waive",
                    }
                ],
                "misuse": ["禁止仅用 mock 断言自证逻辑正确。"],
                "source_refs": ["src:postmortem-2026"],
                "reasons": ["未覆盖边界是复发事故的主要来源。"],
                "method": {
                    "term": "criteria_comparison",
                    "roles": {
                        "criterion": "改动是否覆盖失败路径与边界输入。",
                        "comparison_method": "对照需求变更逐项核验新增断言。",
                        "decision_rule": "无回归断言则打回补充。",
                    },
                },
            },
            {
                "id": "j:rollback",
                "question": "高风险变更是否需要回滚预案？",
                "judgment": "涉及数据结构或配置迁移的发布必须提前演练回滚。",
                "conditions": "生产环境结构性变更。",
                "method": {
                    "term": "tradeoff",
                    "roles": {
                        "options": "直接上线 vs 先验证回滚再上线。",
                        "factors": "发布耗时与不可逆故障风险。",
                        "priority_rule": "可控恢复优先于节省上线窗口。",
                    },
                },
            },
        ],
    )

    mapped = authoring_from_draft(rich_draft, language="zh", author_name="评审官", now=NOW)
    manifest = mapped["authored"]["manifest"]
    payload = mapped["authored"]["payload"]
    assert manifest["compatibility"]["min_loader_version"] == kdna_native.CORE_VERSION
    assert "软件工程" in manifest["keywords"] and "代码评审" in manifest["keywords"]
    assert manifest["lineage"][0]["source_asset_id"] == "asset:work:legacy-review"
    assert payload["judgments"][0]["method"]["method"]["term"] == "criteria_comparison"
    assert payload["judgments"][0]["boundaries"]["state"] == "provided"
    assert payload["judgments"][0]["exceptions"]["state"] == "provided"
    assert payload["judgments"][0]["misuse"]["state"] == "provided"
    assert len(payload["relationships"]) == 1
    assert any(ext.get("definition") == "kdna.reading-sections/1" for ext in payload["extensions"])

    # Real create + install via Studio mapping on @aikdna/kdna-cli@0.47.1
    lib1 = KdnaLibrary(tmp_path / "lib1")
    created = create_from_draft(rich_draft, language="zh", author_name="评审官", library=lib1, now=NOW)
    assert created["ok"] is True, created

    # Real create + install via native kdna.draft/1 -> kdna create --draft
    kdna_draft_doc = build_kdna_draft(rich_draft, language="zh", author_name="评审官", now=NOW)
    assert kdna_draft_doc["format"] == "kdna.draft/1"
    lib2 = KdnaLibrary(tmp_path / "lib2")
    created_draft = create_from_kdna_draft(kdna_draft_doc, library=lib2)
    assert created_draft["ok"] is True, created_draft
    val = kdna_native.validate(str(lib2.root / created_draft["file"]), system=True)
    assert val["ok"] is True, val
