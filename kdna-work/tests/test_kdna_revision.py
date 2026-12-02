"""F2c-1 — revise an installed real asset through source-open/source-pack.

The tests use the configured native CLI to create and revise real assets in
isolated libraries.
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
from pathlib import Path

import pytest

from coworker.tools import kdna_native, kdna_revision
from coworker.tools.kdna_authoring import authoring_from_draft, create_authored, create_from_draft
from coworker.tools.kdna_library import KdnaLibrary
from coworker.tools.kdna_revision import revise_from_draft

REAL_CLI = os.environ.get(kdna_native.ENV_CLI_JS)
requires_cli = pytest.mark.skipif(
    not REAL_CLI, reason="revision tests require COWORKER_KDNA_CLI_JS"
)
NOW = "2026-10-20T00:00:00Z"
REV_NOW = "2026-10-20T01:00:00Z"
BASE_ID = "revise-1"


def base_draft() -> dict:
    return {
        "id": BASE_ID,
        "title": "修订测试",
        "summary": "修订测试基础。",
        "domain": "工作",
        "relation": "mine",
        "version": "1.0",
        "issues": [
            {
                "id": "a",
                "question": "先确认什么？",
                "judgment": "先确认目标。",
                "why": "目标决定步骤。",
                "conditions": "内部工作。",
                "source": "草稿",
            },
            {
                "id": "b",
                "question": "怎样记录？",
                "judgment": "用简短记录保留理由。",
                "why": "便于复核。",
                "conditions": "日常项目。",
                "source": "草稿",
            },
        ],
    }


def revision_draft(**overrides) -> dict:
    draft = {
        "id": BASE_ID,
        "title": "修订测试（新版）",
        "summary": "修订后的目标。",
        "domain": "工作",
        "relation": "mine",
        "version": "1.0.1",
        "issues": [
            {
                "id": "a",
                "question": "先确认什么？",
                "judgment": "先确认目标与约束。",
                "why": "目标和约束共同决定步骤。",
                "conditions": "内部工作与跨团队协作。",
                "source": "草稿",
            },
            {
                "id": "c",
                "question": "谁来做决定？",
                "judgment": "由负责结果的人做最终决定。",
                "why": "责任与决定应一致。",
                "conditions": "需要跨团队协作时。",
                "source": "草稿",
            },
        ],
    }
    draft.update(overrides)
    return draft


def _entries(library: KdnaLibrary) -> dict[str, dict]:
    return {entry["version"]: entry for entry in library.assets()}


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _edits(library: KdnaLibrary, entry: dict) -> dict:
    path = library.root / entry["file"]
    opened = kdna_native.source_open(str(path), entry["asset_sha256"])
    assert opened["ok"] is True, opened
    edits = opened["result"]["edits"]
    assert set(edits) == {"manifest", "payload"}
    return edits


def _create_base(tmp_path: Path) -> tuple[KdnaLibrary, dict, dict]:
    library = KdnaLibrary(tmp_path / "library")
    created = create_from_draft(
        base_draft(),
        language="zh",
        library=library,
        work_dir=tmp_path / "create",
        now=NOW,
    )
    assert created["ok"] is True, created
    assert created["asset_id"] == f"asset:work:{BASE_ID}"
    assert created["version"] == "1.0.0"
    return library, created, _entries(library)["1.0.0"]


def _create_base_with_stated_method(tmp_path: Path) -> tuple[KdnaLibrary, dict]:
    authored = authoring_from_draft(base_draft(), language="zh", now=NOW)["authored"]
    judgment = authored["payload"]["judgments"][0]
    judgment["method"] = {
        "method": {"term": "feeling"},
        "components": [{
            "id": "component:a:preference",
            "method": {"term": "feeling"},
            "role": "个人感受",
            "material_refs": [],
            "statement": "作者在内部工作中的个人偏好。",
        }],
        "bindings": [],
    }
    library = KdnaLibrary(tmp_path / "library")
    created = create_authored(authored, library=library)
    assert created["ok"] is True, created
    return library, created["entry"]


@requires_cli
def test_real_revision_preserves_omitted_judgment_and_reads_both_versions(tmp_path):
    library, created, base_entry = _create_base(tmp_path)
    base_file = library.root / base_entry["file"]
    base_bytes = base_file.read_bytes()
    base_sha = base_entry["asset_sha256"]
    base_edits = _edits(library, base_entry)
    base_b = next(j for j in base_edits["payload"]["judgments"] if j["id"] == "b")

    revised = revise_from_draft(
        revision_draft(),
        asset_id=created["asset_id"],
        base_version=created["version"],
        language="zh",
        library=library,
        work_dir=tmp_path / "revise",
        now=REV_NOW,
        note="补充跨团队约束",
    )
    assert revised["ok"] is True, revised
    assert revised["version"] == "1.0.1"
    assert revised["base_version"] == "1.0.0"
    assert revised["original"]["sha256"] == base_sha
    assert revised["created"]["sha256"] != base_sha.split(":", 1)[1]

    entries = _entries(library)
    assert set(entries) == {"1.0.0", "1.0.1"}
    assert entries["1.0.0"]["asset_sha256"] == base_sha
    assert entries["1.0.1"]["asset_sha256"] == "sha256:" + revised["created"]["sha256"]
    assert base_file.read_bytes() == base_bytes
    assert _sha(base_file) == base_sha.split(":", 1)[1]

    catalog_old = library.native_read(created["asset_id"], "1.0.0", "catalog")
    catalog_new = library.native_read(created["asset_id"], "1.0.1", "catalog")
    assert catalog_old["ok"] is True, catalog_old
    assert catalog_new["ok"] is True, catalog_new
    exact_old = library.native_read(
        created["asset_id"],
        "1.0.0",
        "exact_selection",
        selection={
            "asset_id": created["asset_id"],
            "asset_version": "1.0.0",
            "judgment_ids": ["a"],
        },
    )
    exact_new = library.native_read(
        created["asset_id"],
        "1.0.1",
        "exact_selection",
        selection={
            "asset_id": created["asset_id"],
            "asset_version": "1.0.1",
            "judgment_ids": ["a"],
        },
    )
    assert exact_old["ok"] is True, exact_old
    assert exact_new["ok"] is True, exact_new

    revised_edits = _edits(library, entries["1.0.1"])
    manifest = revised_edits["manifest"]
    payload = revised_edits["payload"]
    assert manifest["asset_id"] == created["asset_id"]
    assert manifest["asset_uid"] == base_edits["manifest"]["asset_uid"]
    assert manifest["asset_type"] == base_edits["manifest"]["asset_type"]
    assert manifest["created_at"] == base_edits["manifest"]["created_at"]
    assert manifest["lineage"] == base_edits["manifest"]["lineage"]
    assert manifest["title"] == "修订测试（新版）"
    assert manifest["version"] == manifest["judgment_version"] == "1.0.1"
    assert payload["asset"]["asset_version"] == payload["asset"]["judgment_version"] == "1.0.1"
    assert manifest["updated_at"] == REV_NOW
    assert manifest["summary"] == "修订后的目标。"

    history = manifest["history"]
    assert history["entries"]
    revision_entry = history["entries"][-1]
    assert revision_entry["version"] == "1.0.1"
    assert revision_entry["judgment_version"] == "1.0.1"
    assert revision_entry["at"] == REV_NOW
    assert revision_entry["affected_refs"] == [
        {"kind": "judgment", "id": "a"},
        {"kind": "judgment", "id": "c"},
    ]
    assert revision_entry["actor_refs"] == []
    assert revision_entry["summary"] == "补充跨团队约束"

    judgments = {j["id"]: j for j in payload["judgments"]}
    assert list(payload["reading_order"]) == ["a", "c", "b"]
    assert set(judgments) == {"a", "b", "c"}
    assert judgments["a"]["result"]["value"]["value"] == "先确认目标与约束。"
    assert judgments["a"]["scope"]["statement"] == "内部工作与跨团队协作。"
    assert judgments["a"]["method"]["components"][1]["statement"] == "目标和约束共同决定步骤。"
    assert judgments["c"]["result"]["value"]["value"] == "由负责结果的人做最终决定。"
    # The omitted original judgment is preserved exactly, not silently deleted.
    assert judgments["b"] == base_b
    assert judgments["b"]["result"]["value"]["value"] == "用简短记录保留理由。"
    assert judgments["a"]["boundaries"] == base_edits["payload"]["judgments"][0]["boundaries"]
    assert all(j["method"]["method"]["term"] == "other" for j in judgments.values())
    assert payload["asset_capability"] == "asserted_answers"

    # Cold reopen sees both versions and both remain readable.
    reopened = KdnaLibrary(tmp_path / "library")
    assert {entry["version"] for entry in reopened.assets()} == {"1.0.0", "1.0.1"}
    assert reopened.native_read(created["asset_id"], "1.0.1", "catalog")["ok"] is True
    assert reopened.native_read(created["asset_id"], "1.0.0", "catalog")["ok"] is True


@requires_cli
def test_expected_a_mismatch_blocks_without_side_effects(tmp_path):
    library, created, base_entry = _create_base(tmp_path)
    base_file = library.root / base_entry["file"]
    base_bytes = base_file.read_bytes()
    index_path = library.index_path
    data = json.loads(index_path.read_text(encoding="utf-8"))
    data["assets"][0]["asset_sha256"] = "sha256:" + "0" * 64
    index_path.write_text(json.dumps(data), encoding="utf-8")
    assets_before = sorted(path.name for path in library.assets_dir.glob("*.kdna"))

    result = revise_from_draft(
        revision_draft(),
        asset_id=created["asset_id"],
        base_version=created["version"],
        language="zh",
        library=library,
        work_dir=tmp_path / "revise",
        now=REV_NOW,
    )
    assert result["ok"] is False
    assert result["code"] == "KDNA_REVISION_EXPECTED_A_MISMATCH"
    assert base_file.read_bytes() == base_bytes
    assert not (tmp_path / "revise" / "revised.kdna").exists()
    assert sorted(path.name for path in library.assets_dir.glob("*.kdna")) == assets_before
    assert len(library.assets()) == 1


@requires_cli
def test_revision_requires_a_new_version(tmp_path):
    library, created, base_entry = _create_base(tmp_path)
    base_file = library.root / base_entry["file"]
    before = base_file.read_bytes()
    result = revise_from_draft(
        revision_draft(version="1.0.0"),
        asset_id=created["asset_id"],
        base_version=created["version"],
        language="zh",
        library=library,
        work_dir=tmp_path / "revise",
        now=REV_NOW,
    )
    assert result["ok"] is False
    assert result["code"] == "KDNA_REVISION_VERSION_NOT_NEW"
    assert base_file.read_bytes() == before
    assert len(library.assets()) == 1
    assert not (tmp_path / "revise" / "revised.kdna").exists()


@requires_cli
def test_revision_version_must_be_greater(tmp_path):
    library, created, base_entry = _create_base(tmp_path)
    base_file = library.root / base_entry["file"]
    before = base_file.read_bytes()
    result = revise_from_draft(
        revision_draft(version="0.9.9"),
        asset_id=created["asset_id"],
        base_version=created["version"],
        language="zh",
        library=library,
        work_dir=tmp_path / "revise",
        now=REV_NOW,
    )
    assert result["ok"] is False
    assert result["code"] == "KDNA_REVISION_VERSION_NOT_NEW"
    assert base_file.read_bytes() == before
    assert len(library.assets()) == 1
    assert not (tmp_path / "revise" / "revised.kdna").exists()


@requires_cli
@pytest.mark.parametrize("omit_judgment", [False, True])
def test_no_effective_changes_creates_no_version(tmp_path, omit_judgment):
    library, created, base_entry = _create_base(tmp_path)
    base_file = library.root / base_entry["file"]
    before = base_file.read_bytes()
    unchanged = base_draft()
    unchanged["version"] = "1.0.1"
    if omit_judgment:
        unchanged["issues"] = unchanged["issues"][:1]
    result = revise_from_draft(
        unchanged,
        asset_id=created["asset_id"],
        base_version=created["version"],
        language="zh",
        library=library,
        work_dir=tmp_path / "revise",
        now=REV_NOW,
        note="撤回 b" if omit_judgment else "这只是一次版本号变化",
    )
    assert result["ok"] is False
    assert result["code"] == "KDNA_REVISION_NO_CHANGES"
    assert result["detail"]["mapping"]["content_changed"] is False
    assert len(library.assets()) == 1
    assert base_file.read_bytes() == before
    assert not (tmp_path / "revise" / "revised.kdna").exists()


@pytest.mark.parametrize("ids", [None, "a", ["a", "a"], [" a "], [{}]])
def test_withdrawal_ids_require_an_explicit_unique_array(tmp_path, ids):
    result = revise_from_draft(
        revision_draft(withdrawn_judgment_ids=ids), asset_id=f"asset:work:{BASE_ID}",
        base_version="1.0.0", language="zh", library=KdnaLibrary(tmp_path / "library"), now=REV_NOW,
    )
    assert result["code"] == "KDNA_REVISION_WITHDRAWAL_INVALID"


@requires_cli
@pytest.mark.parametrize("retained_reference", ["declaration", "history"])
def test_explicit_withdrawal_refuses_to_break_retained_references(tmp_path, retained_reference):
    base = authoring_from_draft(base_draft(), language="zh", now=NOW)["authored"]
    if retained_reference == "declaration":
        base["payload"]["actors"] = [{"id": "actor:declarer", "kind": "anonymous"}]
        base["payload"]["declarations"]["boundaries"] = {"state": "provided", "value": [{
            "id": "boundary:shared", "declared_by": "actor:declarer", "statement": "同时约束两条判断。",
            "effect": "limit", "applies_to": {"kind": "judgments", "judgment_refs": ["a", "b"]}, "exception_refs": [],
        }]}
    else:
        base["manifest"]["history"]["entries"] = [{
            "id": "revision:initial", "version": "1.0.0", "judgment_version": "1.0.0", "at": NOW,
            "summary": "此前变更了第二条。", "actor_refs": [], "affected_refs": [{"kind": "judgment", "id": "b"}],
        }]
    library = KdnaLibrary(tmp_path / "library")
    created = create_authored(base, library=library)
    assert created["ok"], created
    original = library.root / created["entry"]["file"]
    original_sha = _sha(original)
    draft = {**base_draft(), "version": "1.0.1", "withdrawn_judgment_ids": ["b"]}
    result = revise_from_draft(draft, asset_id=created["asset_id"], base_version=created["version"],
                               library=library, work_dir=tmp_path / "revise", language="zh", now=REV_NOW)
    assert result["code"] == ("KDNA_REVISION_WITHDRAWAL_REFERENCED" if retained_reference == "declaration"
                              else "KDNA_REVISION_WITHDRAWAL_HISTORY_REFERENCE"), result
    assert _sha(original) == original_sha and len(library.assets()) == 1
    assert not (tmp_path / "revise" / "revised.kdna").exists()


@requires_cli
def test_withdrawal_anchors_work_history_to_each_verified_exact_version(tmp_path):
    library, created, _base_entry = _create_base(tmp_path)
    asset_id = created["asset_id"]
    prior_version = created["version"]
    for version, statement in [("1.0.1", "记录理由和责任人。"), ("1.0.2", "记录理由、责任人和期限。")]:
        draft = base_draft()
        draft["version"] = version
        draft["issues"][1]["judgment"] = statement
        revised = revise_from_draft(draft, asset_id=asset_id, base_version=prior_version,
                                    library=library, language="zh", now=REV_NOW)
        assert revised["ok"], revised
        prior_version = version

    entries = _entries(library)
    original_digests = {v: _sha(library.root / entry["file"]) for v, entry in entries.items()}
    original = _edits(library, entries[prior_version])
    original_history = original["manifest"]["history"]["entries"]
    assert [r["affected_refs"] for r in original_history] == [[{"kind": "judgment", "id": "b"}]] * 2
    withdrawal = {**base_draft(), "version": "1.0.3", "issues": [], "withdrawn_judgment_ids": ["b"]}

    incomplete_library = KdnaLibrary(tmp_path / "incomplete-library")
    installed = incomplete_library.install(library.root / entries[prior_version]["file"], validator="native")
    assert installed["ok"], installed
    refused = revise_from_draft(withdrawal, asset_id=asset_id, base_version=prior_version,
                                library=incomplete_library, language="zh", now=REV_NOW)
    assert refused["code"] == "KDNA_REVISION_WITHDRAWAL_HISTORY_REFERENCE", refused
    assert len(incomplete_library.assets()) == 1

    resolved = revise_from_draft(withdrawal, asset_id=asset_id, base_version=prior_version,
                                 library=library, language="zh", now=REV_NOW)
    assert resolved["ok"], resolved
    new = _edits(library, _entries(library)[resolved["version"]])
    assert new["payload"]["judgments"] == original["payload"]["judgments"][:1]
    history = new["manifest"]["history"]["entries"]
    for old_entry, retained in zip(original_history, history[:-1], strict=True):
        exact = {"asset_id": asset_id, "asset_version": old_entry["version"], "judgment_version": old_entry["judgment_version"]}
        assert retained == {**old_entry, "affected_refs": [{"kind": "judgment", "id": "b", "asset": exact}]}
        selected = library.native_read(asset_id, old_entry["version"], "exact_selection", selection={
            "asset_id": asset_id, "asset_version": old_entry["version"], "judgment_ids": ["b"],
        })
        assert selected["ok"] and selected["status"] == "ready", selected
    assert history[-1]["affected_refs"] == [{"kind": "judgment", "id": "b", "asset": original["payload"]["asset"]}]
    assert {v: _sha(library.root / entry["file"]) for v, entry in entries.items()} == original_digests


@requires_cli
@pytest.mark.parametrize("changed_field", ["title", "summary"])
def test_asset_metadata_only_revision_references_the_native_asset_uid(tmp_path, changed_field):
    library, created, original_entry = _create_base(tmp_path)
    original = _edits(library, original_entry)
    original_path = library.root / original_entry["file"]
    before = _sha(original_path)
    draft = base_draft()
    draft["version"] = "1.0.1"
    draft[changed_field] = "校对后的资产说明"
    result = revise_from_draft(draft, asset_id=created["asset_id"], base_version=created["version"],
                               language="zh", library=library, note="仅更新资产说明。", now=REV_NOW)
    assert result["ok"], result
    current = _edits(library, _entries(library)[result["version"]])
    assert current["manifest"][changed_field] == draft[changed_field]
    assert current["manifest"]["history"]["entries"][-1]["affected_refs"] == [
        {"kind": "asset", "id": original["manifest"]["asset_uid"]},
    ]
    assert current["payload"]["judgments"] == original["payload"]["judgments"]
    assert result["mapping"]["changed_judgment_ids"] == []
    assert _sha(original_path) == before


@requires_cli
def test_unmapped_reasons_are_reported_in_no_change_notes(tmp_path):
    library, entry = _create_base_with_stated_method(tmp_path)
    base_edits = _edits(library, entry)
    issues = []
    for index, judgment in enumerate(base_edits["payload"]["judgments"]):
        text = (
            judgment.get("result", {}).get("value", {}).get("value")
            or judgment.get("formation_rule", {}).get("statement")
            or ""
        )
        issues.append({
            "id": judgment["id"],
            "question": judgment["focus"],
            "judgment": text,
            "why": "新的依据只在草稿里说明，但原判断使用了具体方法。" if index == 0 else "",
            "conditions": "",
        })
    result = revise_from_draft(
        {
            "id": "official-no-change",
            "title": base_edits["manifest"]["title"],
            "summary": base_edits["manifest"]["summary"],
            "version": "1.0.1",
            "issues": issues,
        },
        asset_id=entry["asset_id"],
        base_version=entry["version"],
        language="zh",
        library=library,
        work_dir=tmp_path / "revise",
        now=REV_NOW,
    )
    assert result["ok"] is False
    assert result["code"] == "KDNA_REVISION_NO_CHANGES"
    notes = result["detail"]["mapping"]["notes"]
    assert "method_preserved:feeling" in notes, notes
    assert any(note.startswith("scope_preserved:") for note in notes), notes
    assert len(library.assets()) == 1
    assert not (tmp_path / "revise" / "revised.kdna").exists()


class _PostInstallChangeLibrary:
    """Delegates to a real library, then mutates the base file after install."""

    def __init__(self, real: KdnaLibrary, base_path: Path, *, rollback_ok: bool = True):
        self.real = real
        self.root = real.root
        self.base_path = base_path
        self.rollback_ok = rollback_ok
        self.removed: list[tuple[str, str]] = []

    def entry(self, asset_id, version=None):
        return self.real.entry(asset_id, version)

    def install(self, asset_path, source="local", **kwargs):
        result = self.real.install(asset_path, source=source, **kwargs)
        if result.get("ok"):
            self.base_path.write_bytes(self.base_path.read_bytes() + b"x")
        return result

    def uninstall(self, asset_id, version=None):
        self.removed.append((asset_id, version))
        if self.rollback_ok:
            return self.real.uninstall(asset_id, version=version)
        return {"ok": False, "error": "rollback failed"}


@requires_cli
def test_original_change_after_install_rolls_back_new_version(tmp_path):
    library, created, base_entry = _create_base(tmp_path)
    base_file = library.root / base_entry["file"]
    fake = _PostInstallChangeLibrary(library, base_file, rollback_ok=True)
    result = revise_from_draft(
        revision_draft(),
        asset_id=created["asset_id"],
        base_version=created["version"],
        language="zh",
        library=fake,
        work_dir=tmp_path / "revise",
        now=REV_NOW,
    )
    assert result["ok"] is False
    assert result["code"] == "KDNA_REVISION_ORIGINAL_CHANGED"
    assert result["installed_partial"] is False
    assert result["rollback"]["ok"] is True
    assert fake.removed == [(created["asset_id"], "1.0.1")]
    assert {entry["version"] for entry in library.assets()} == {"1.0.0"}
    assert not (tmp_path / "revise" / "revised.kdna").exists()


@requires_cli
def test_original_change_with_failed_rollback_exposes_partial(tmp_path):
    library, created, base_entry = _create_base(tmp_path)
    base_file = library.root / base_entry["file"]
    fake = _PostInstallChangeLibrary(library, base_file, rollback_ok=False)
    result = revise_from_draft(
        revision_draft(),
        asset_id=created["asset_id"],
        base_version=created["version"],
        language="zh",
        library=fake,
        work_dir=tmp_path / "revise",
        now=REV_NOW,
    )
    assert result["ok"] is False
    assert result["code"] == "KDNA_REVISION_INSTALL_PARTIAL"
    assert result["installed_partial"] is True
    assert result["entry"]["version"] == "1.0.1"
    assert fake.removed == [(created["asset_id"], "1.0.1")]
    assert {entry["version"] for entry in library.assets()} == {"1.0.0", "1.0.1"}
    assert not (tmp_path / "revise" / "revised.kdna").exists()


@requires_cli
def test_version_collision_leaves_both_existing_versions_unchanged(tmp_path):
    library, created, base_entry = _create_base(tmp_path)
    base_file = library.root / base_entry["file"]
    base_bytes = base_file.read_bytes()
    first = revise_from_draft(
        revision_draft(),
        asset_id=created["asset_id"],
        base_version=created["version"],
        language="zh",
        library=library,
        work_dir=tmp_path / "first",
        now=REV_NOW,
    )
    assert first["ok"] is True, first
    first_entries = _entries(library)
    assert set(first_entries) == {"1.0.0", "1.0.1"}
    first_sha = first_entries["1.0.1"]["asset_sha256"]

    second = revise_from_draft(
        revision_draft(title="另一个同名版本"),
        asset_id=created["asset_id"],
        base_version="1.0.0",
        language="zh",
        library=library,
        work_dir=tmp_path / "second",
        now="2026-10-20T02:00:00Z",
    )
    assert second["ok"] is False
    assert second["code"] == "KDNA_REVISION_INSTALL_FAILED"
    assert "version collision" in second["detail"]["install"]["error"]
    assert not (tmp_path / "second" / "revised.kdna").exists()
    assert base_file.read_bytes() == base_bytes
    entries = _entries(library)
    assert set(entries) == {"1.0.0", "1.0.1"}
    assert entries["1.0.1"]["asset_sha256"] == first_sha
    assert len(library.assets()) == 2


class _MismatchRevisionLibrary:
    """Delegates reads to a real library but installs a mismatched entry."""

    def __init__(self, real: KdnaLibrary, *, rollback_ok: bool = True):
        self.real = real
        self.root = real.root
        self.rollback_ok = rollback_ok
        self.installed: list[dict] = []
        self.removed: list[tuple[str, str]] = []

    def entry(self, asset_id, version=None):
        return self.real.entry(asset_id, version)

    def install(self, asset_path, source="local", **kwargs):
        entry = {
            "asset_id": f"asset:work:{BASE_ID}",
            "version": "1.0.1",
            "asset_sha256": "sha256:" + "0" * 64,
            "file": "assets/fake.kdna",
        }
        self.installed.append(entry)
        return {"ok": True, "entry": entry}

    def uninstall(self, asset_id, version=None):
        self.removed.append((asset_id, version))
        if self.rollback_ok:
            return {"ok": True, "removed": {"asset_id": asset_id, "version": version}}
        return {"ok": False, "error": "rollback failed"}


@requires_cli
def test_mismatched_revision_install_is_rolled_back(tmp_path):
    library, created, _base_entry = _create_base(tmp_path)
    fake = _MismatchRevisionLibrary(library, rollback_ok=True)
    result = revise_from_draft(
        revision_draft(),
        asset_id=created["asset_id"],
        base_version=created["version"],
        language="zh",
        library=fake,
        work_dir=tmp_path / "revise",
        now=REV_NOW,
    )
    assert result["ok"] is False
    assert result["code"] == "KDNA_REVISION_INSTALL_MISMATCH"
    assert result["installed_partial"] is False
    assert fake.removed == [(created["asset_id"], "1.0.1")]
    assert not (tmp_path / "revise" / "revised.kdna").exists()
    assert set(_entries(library)) == {"1.0.0"}


@requires_cli
def test_source_open_failure_leaves_no_partial(tmp_path, monkeypatch):
    library, created, base_entry = _create_base(tmp_path)
    base_file = library.root / base_entry["file"]
    before = base_file.read_bytes()
    monkeypatch.setattr(
        kdna_revision._native,
        "source_open",
        lambda *args, **kwargs: {"ok": False, "status": "rejected", "error": "SOURCE_DIGEST_MISMATCH"},
    )
    result = revise_from_draft(
        revision_draft(),
        asset_id=created["asset_id"],
        base_version=created["version"],
        language="zh",
        library=library,
        work_dir=tmp_path / "revise",
        now=REV_NOW,
    )
    assert result["ok"] is False
    assert result["code"] == "KDNA_REVISION_SOURCE_OPEN_FAILED"
    assert len(library.assets()) == 1
    assert base_file.read_bytes() == before
    assert not (tmp_path / "revise" / "revised.kdna").exists()


@requires_cli
def test_source_pack_failure_leaves_no_partial(tmp_path, monkeypatch):
    library, created, base_entry = _create_base(tmp_path)
    base_file = library.root / base_entry["file"]
    before = base_file.read_bytes()
    monkeypatch.setattr(
        kdna_revision._native,
        "source_pack",
        lambda *args, **kwargs: {"ok": False, "status": "rejected", "result": {"status": "rejected"}},
    )
    result = revise_from_draft(
        revision_draft(),
        asset_id=created["asset_id"],
        base_version=created["version"],
        language="zh",
        library=library,
        work_dir=tmp_path / "revise",
        now=REV_NOW,
    )
    assert result["ok"] is False
    assert result["code"] == "KDNA_REVISION_SOURCE_PACK_FAILED"
    assert len(library.assets()) == 1
    assert base_file.read_bytes() == before
    assert not (tmp_path / "revise" / "revised.kdna").exists()


@requires_cli
def test_revision_preserves_a_stated_method_and_untouched_fields(tmp_path):
    library, entry = _create_base_with_stated_method(tmp_path)
    base_edits = _edits(library, entry)
    original_judgments = {j["id"]: j for j in base_edits["payload"]["judgments"]}
    issues = []
    for judgment in base_edits["payload"]["judgments"]:
        text = (
            judgment.get("result", {}).get("value", {}).get("value")
            or judgment.get("formation_rule", {}).get("statement")
            or ""
        )
        issues.append({
            "id": judgment["id"],
            "question": judgment["focus"],
            "judgment": text,
            "why": "",
            "conditions": "",
        })
    first = issues[0]["id"]
    issues[0]["judgment"] = issues[0]["judgment"] + "（修订补充）"
    draft = {
        "id": "official-revision",
        "title": "官方合同修订",
        "version": "1.0.1",
        "issues": issues,
    }
    result = revise_from_draft(
        draft,
        asset_id=entry["asset_id"],
        base_version=entry["version"],
        language="zh",
        library=library,
        work_dir=tmp_path / "revise",
        now=REV_NOW,
    )
    assert result["ok"] is True, result
    revised_entry = _entries(library)["1.0.1"]
    revised_edits = _edits(library, revised_entry)
    revised_judgments = {j["id"]: j for j in revised_edits["payload"]["judgments"]}
    assert set(revised_judgments) == set(original_judgments)
    for jid, judgment in revised_judgments.items():
        assert judgment["method"] == original_judgments[jid]["method"]
        assert judgment["boundaries"] == original_judgments[jid]["boundaries"]
        assert judgment["exceptions"] == original_judgments[jid]["exceptions"]
        assert judgment["misuse"] == original_judgments[jid]["misuse"]
    assert revised_judgments[first]["result"]["value"]["value"].endswith("（修订补充）")
    assert revised_judgments[first]["method"]["method"]["term"] == "feeling"
    assert revised_edits["payload"]["asset_capability"] == (
        base_edits["payload"]["asset_capability"]
    )


@requires_cli
def test_author_revise_route_uses_the_library_singleton(tmp_path, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from coworker.server.library_routes import register_library_routes

    monkeypatch.setenv("COWORKER_LIBRARY_DIR", str(tmp_path / "library"))
    library = KdnaLibrary(tmp_path / "library")
    created = create_from_draft(
        base_draft(),
        language="zh",
        library=library,
        work_dir=tmp_path / "create",
        now=NOW,
    )
    assert created["ok"] is True, created
    app = FastAPI()
    register_library_routes(app, None)
    client = TestClient(app)

    response = client.post(
        "/v1/library/author-revise",
        json={
            "draft": revision_draft(),
            "asset_id": created["asset_id"],
            "base_version": created["version"],
            "language": "zh",
        },
    )
    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True, body
    assert body["version"] == "1.0.1"
    assert {entry["version"] for entry in library.assets()} == {"1.0.0", "1.0.1"}

    missing = client.post("/v1/library/author-revise", json={"language": "zh"})
    assert missing.status_code == 200
    assert missing.json()["code"] == "KDNA_REVISION_DRAFT_INVALID"


@requires_cli
def test_failed_revision_rollback_exposes_partial_entry(tmp_path):
    library, created, _base_entry = _create_base(tmp_path)
    fake = _MismatchRevisionLibrary(library, rollback_ok=False)
    result = revise_from_draft(
        revision_draft(),
        asset_id=created["asset_id"],
        base_version=created["version"],
        language="zh",
        library=fake,
        work_dir=tmp_path / "revise",
        now=REV_NOW,
    )
    assert result["ok"] is False
    assert result["code"] == "KDNA_REVISION_INSTALL_PARTIAL"
    assert result["installed_partial"] is True
    assert result["entry"]["asset_id"] == created["asset_id"]
    assert result["entry"]["version"] == "1.0.1"
    assert fake.removed == [(created["asset_id"], "1.0.1")]
    assert not (tmp_path / "revise" / "revised.kdna").exists()
