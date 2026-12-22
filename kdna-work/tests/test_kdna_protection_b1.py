"""F4-2b1 — protected inspect/import/rekey/evidence/validation (backend only).

All assets are temporary and all key material is held by an in-memory fake
store unless a test explicitly exercises the Node resolution. No real Keychain,
network, model or UI is involved.
"""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import sys
import uuid
import zipfile
from pathlib import Path

import pytest

import coworker.tools.kdna_protection as protection_module
from coworker.tools import kdna_native
from coworker.tools.kdna_authoring import authoring_from_draft
from coworker.tools.kdna_library import (
    MAX_MANIFEST_BYTES,
    PROTECTED_NEUTRAL_TITLE,
    KdnaLibrary,
    _native_manifest,
    _safe_version,
    _sha256,
)
from coworker.tools.kdna_protection import (
    SERVICE,
    InMemoryKeyStore,
    KdnaProtectionService,
)

REAL_CLI = os.environ.get(kdna_native.ENV_CLI_JS)
pytestmark = pytest.mark.skipif(
    not REAL_CLI, reason="F4-2b1 tests require COWORKER_KDNA_CLI_JS"
)
NOW = "2026-10-20T00:00:00Z"
REV_NOW = "2026-10-20T01:00:00Z"
SENSITIVE = (
    "EXTERNAL-TITLE-8a1",
    "EXTERNAL-SUMMARY-8a1",
    "EXTERNAL-KEYWORD-8a1",
    "EXTERNAL-DOMAIN-8a1",
)
REPO = Path(__file__).resolve().parents[1]


class FakeKeyStore(InMemoryKeyStore):
    pass


def make(tmp_path: Path):
    library = KdnaLibrary(tmp_path / "library")
    store = FakeKeyStore()
    service = KdnaProtectionService(
        library, key_store=store, work_root=tmp_path / "work"
    )
    return library, store, service


def draft(version: str = "1.0", *, sensitive: bool = False) -> dict:
    title = SENSITIVE[0] if sensitive else "Neutral title"
    summary = SENSITIVE[1] if sensitive else "Neutral summary."
    return {
        "id": "external-draft",
        "title": title,
        "summary": summary,
        "domain": "work",
        "relation": "mine",
        "version": version,
        "issues": [{
            "id": "a",
            "question": "Neutral question?",
            "judgment": "Neutral judgment.",
            "why": "Neutral reason.",
            "conditions": "internal",
            "source": "draft",
        }],
    }


FORBIDDEN_PROTECTION_KEYS = {"password", "wrapped_key", "salt", "kdf_params"}


def assert_no_forbidden_keys(value, path="root") -> None:
    """Recursively reject key material names anywhere in an index/response."""
    if isinstance(value, dict):
        for key, child in value.items():
            assert key not in FORBIDDEN_PROTECTION_KEYS, f"{path}.{key}"
            assert_no_forbidden_keys(child, f"{path}.{key}")
    elif isinstance(value, list):
        for index, child in enumerate(value):
            assert_no_forbidden_keys(child, f"{path}[{index}]")


def index_text(library: KdnaLibrary) -> str:
    return (library.root / "library.json").read_text(encoding="utf-8")


def manifest_of(path: Path) -> dict:
    with zipfile.ZipFile(path) as container:
        return json.loads(container.read("kdna.json"))


def key_for(store: FakeKeyStore, asset_id: str, version: str) -> str:
    value = store.get(SERVICE, f"{asset_id}@{version}:slot0")
    assert value
    return value


def external_protected(tmp_path: Path, service: KdnaProtectionService, *, password_only: bool = False):
    """A protected file whose manifest carries sensitive external metadata."""
    authored = authoring_from_draft(
        draft("1.0", sensitive=True), language="zh", now=NOW
    )
    authored["authored"]["manifest"]["keywords"] = [SENSITIVE[2]]
    authored["authored"]["manifest"]["asset_type"] = "domain"
    authored_json = tmp_path / "external-authored.json"
    authored_json.write_text(
        json.dumps(authored["authored"], ensure_ascii=False), encoding="utf-8"
    )
    normal = tmp_path / "external-normal.kdna"
    created = kdna_native.create(str(authored_json), str(normal))
    assert created["ok"] is True, created
    manifest = _native_manifest(normal)
    assert manifest["title"] == SENSITIVE[0]
    device = protection_module._token()
    recovery = protection_module._recovery_code()
    protected = tmp_path / "external-protected.kdna"
    slots = [{"slot": "password" if password_only else "device", "kdf_profile": "scrypt-sha256", "password": device}]
    if not password_only:
        slots.append({"slot": "recovery", "kdf_profile": "scrypt-sha256", "password": recovery})
    result = service._run_host({
        "op": "create",
        "input": str(normal),
        "output": str(protected),
        "asset_uid": manifest["asset_uid"],
        "slots": slots,
    })
    assert result["ok"] is True, result
    return protected, recovery, manifest, device


def test_passwordless_inspect_matches_admitted_and_exposes_no_secrets(tmp_path):
    library, store, service = make(tmp_path)
    created = service.create_personal(
        draft("1.0"), language="zh", recovery=True, now=NOW
    )
    asset_id, version = created["asset_id"], created["version"]
    path = library.root / created["entry"]["file"]
    inspected = service.inspect_protected(str(path))
    assert inspected["ok"] is True, inspected
    assert set(inspected) == {
        "ok", "operation", "protected", "manifest", "digests", "slots",
        "has_recovery",
    }
    assert set(inspected["manifest"]) == {
        "asset_id", "version", "asset_uid"
    }
    assert inspected["manifest"]["asset_id"] == asset_id
    assert inspected["manifest"]["version"] == version
    assert inspected["digests"]["A"] == _sha256(path)
    assert [row["slot"] for row in inspected["slots"]] == ["device", "recovery"]
    assert [row["index"] for row in inspected["slots"]] == [0, 1]
    assert all(row["kdf_profile"] == "scrypt-sha256" for row in inspected["slots"])
    assert inspected["has_recovery"] is True
    assert_no_forbidden_keys(inspected)
    text = json.dumps(inspected, ensure_ascii=False)
    for forbidden in (
        "title", "summary", "plaintext_digest", "wrapped_key", "salt",
        "kdf_params", created["recovery_code"],
    ):
        assert forbidden not in text

    read = service.read_protected(asset_id, version=version, mode="catalog")
    assert read["ok"] is True
    assert inspected["digests"]["C"] == read["digests"]["C"]["observed"]
    assert inspected["digests"]["E"] == read["digests"]["E"]["observed"]
    assert read["last_read"]["source"] == "protected_read"
    assert read["last_read"]["plaintext_digest"].startswith("sha256:")

    revised = service.revise_personal(
        draft("1.0.1"),
        asset_id=asset_id,
        base_version=version,
        language="zh",
        recovery_code=created["recovery_code"],
        now=REV_NOW,
    )
    assert revised["ok"] is True, revised
    revised_path = library.root / revised["entry"]["file"]
    revised_inspect = service.inspect_protected(str(revised_path))
    revised_read = service.read_protected(asset_id, version="1.0.1", mode="catalog")
    assert revised_inspect["ok"] is True
    assert revised_inspect["digests"]["A"] == _sha256(revised_path)
    assert revised_inspect["digests"]["C"] == revised_read["digests"]["C"]["observed"]
    assert revised_inspect["digests"]["E"] == revised_read["digests"]["E"]["observed"]

    normal = tmp_path / "normal.kdna"
    authored = authoring_from_draft(draft("2.0"), language="zh", now=NOW)
    authored_json = tmp_path / "normal.json"
    authored_json.write_text(
        json.dumps(authored["authored"], ensure_ascii=False), encoding="utf-8"
    )
    assert kdna_native.create(str(authored_json), str(normal))["ok"] is True
    not_protected = service.inspect_protected(str(normal))
    assert not_protected["ok"] is False
    assert not_protected["code"] == "KDNA_PROTECTION_NOT_PROTECTED"

    bad = tmp_path / "bad.kdna"
    with zipfile.ZipFile(bad, "w") as container:
        container.writestr("kdna.json", json.dumps({"format_version": "0.6.0"}))
        container.writestr("payload.kdnab", b"not-an-envelope")
    unsupported = service.inspect_protected(str(bad))
    assert unsupported["ok"] is False
    assert unsupported["code"] == "KDNA_PROTECTION_INSPECT_UNSUPPORTED"

    link = tmp_path / "link.kdna"
    link.symlink_to(path)
    rejected = service.inspect_protected(str(link))
    assert rejected["ok"] is False
    assert rejected["input_error"] is True
    assert rejected["code"] == "KDNA_PROTECTION_PATH_INVALID"


def test_password_import_can_keep_the_exact_encrypted_original(tmp_path):
    library, store, service = make(tmp_path)
    source, _, _, password = external_protected(tmp_path, service, password_only=True)
    expected = source.read_bytes()
    refused = service.import_protected(str(source), password="synthetic wrong password", rewrap_to_vault=False)
    assert refused["code"] == "KDNA_PROTECTION_AUTHENTICATION_FAILED"
    assert library.assets(include_hidden=True) == []

    result = service.import_protected(str(source), password=password, rewrap_to_vault=False)
    assert result["ok"] is True, result
    entry = result["entry"]
    assert (library.root / entry["file"]).read_bytes() == expected == source.read_bytes()
    assert entry["asset_sha256"] == _sha256(source)
    assert entry["protection"]["has_recovery"] is False
    assert entry["protection"]["key_ref"] is None
    assert store.get(SERVICE, f"{entry['asset_id']}@{entry['version']}:slot0") is None
    assert password not in index_text(library)
    assert_no_forbidden_keys(result)
    read = service.read_protected(entry["asset_id"], version=entry["version"], mode="catalog", password=password)
    assert read["ok"] is True
    assert read["digests"]["A"]["observed"] == entry["asset_sha256"]


def test_import_reads_before_install_and_neutralizes_external_metadata(tmp_path):
    library, store, service = make(tmp_path)
    protected, recovery, external_manifest, device = external_protected(
        tmp_path, service
    )
    assert SENSITIVE[0] in protected.read_bytes().decode("latin-1")
    original = protected.read_bytes()

    library_b, store_b, service_b = make(tmp_path / "b")
    inspected = service_b.inspect_protected(str(protected))
    assert inspected["ok"] is True
    assert SENSITIVE[0] not in json.dumps(inspected, ensure_ascii=False)

    wrong = service_b.import_protected(
        str(protected), recovery_code="A" * 64, visibility="hidden"
    )
    assert wrong["ok"] is False
    assert wrong["code"] == "KDNA_PROTECTION_AUTHENTICATION_FAILED"
    assert library_b.assets(include_hidden=True) == []
    assert list((tmp_path / "b" / "work").iterdir()) == []
    assert protected.read_bytes() == original

    missing = service_b.import_protected(
        str(protected), recovery_code="", visibility="hidden"
    )
    assert missing["ok"] is False
    assert missing["input_error"] is True
    assert library_b.assets(include_hidden=True) == []

    imported = service_b.import_protected(
        str(protected),
        recovery_code=recovery,
        visibility="hidden",
        label="用户标签",
    )
    assert imported["ok"] is True, imported
    assert imported["imported"] is True
    assert imported["already_present"] is False
    assert imported["needs_device_binding"] is True
    entry = imported["entry"]
    assert entry["protected"] is True
    assert entry["visibility"] == "hidden"
    assert entry["title"] == "用户标签"
    assert entry["summary"] == ""
    assert entry["keywords"] == []
    assert entry["domain"] == ""
    assert entry["label"] == "用户标签"
    protection = entry["protection"]
    assert protection["key_ref"] is None
    assert "inspect" in protection and "last_read" in protection
    assert protection["last_read"]["plaintext_digest"].startswith("sha256:")
    assert all("password" not in row for row in protection["inspect"]["slots"])
    assert_no_forbidden_keys(protection)
    assert_no_forbidden_keys(imported)
    assert SENSITIVE[0] not in index_text(library_b)
    assert SENSITIVE[1] not in index_text(library_b)
    assert SENSITIVE[2] not in index_text(library_b)
    assert recovery not in index_text(library_b)
    assert SENSITIVE[0] in protected.read_bytes().decode("latin-1")
    assert protected.read_bytes() == original

    read = service_b.read_protected(
        imported["asset_id"], version=imported["version"], recovery_code=recovery
    )
    assert read["ok"] is True
    assert read["slot_index"] == 1
    no_device = service_b.read_protected(
        imported["asset_id"], version=imported["version"]
    )
    assert no_device["ok"] is False
    assert no_device["code"] == "KDNA_PROTECTION_KEY_MISSING"

    bound = service_b.bind_device(
        imported["asset_id"],
        imported["version"],
        recovery_code=recovery,
        slot_index=1,
        now=REV_NOW,
    )
    assert bound["ok"] is True, bound
    assert [row["slot"] for row in bound["slots"]] == ["device", "recovery"]
    assert service_b.read_protected(
        imported["asset_id"], version=bound["version"]
    )["ok"] is True
    assert service_b.read_protected(
        imported["asset_id"], version=bound["version"], recovery_code=recovery
    )["ok"] is True
    assert library_b.entry(
        imported["asset_id"], imported["version"]
    )["entry"]["protection"]["key_ref"] is None
    assert bound["entry"]["protection"]["key_ref"] is not None
    assert protected.read_bytes() == original

    again = service_b.import_protected(
        str(protected), recovery_code=recovery, visibility="hidden"
    )
    assert again["ok"] is True
    assert again["already_present"] is True
    versions = [
        row["version"] for row in library_b.assets(include_hidden=True)
        if row["asset_id"] == imported["asset_id"]
    ]
    assert versions.count(imported["version"]) == 1
    assert bound["version"] in versions

    (library_b.root / "library.json").unlink()
    rebuilt = library_b.reindex(protection_inspector=service_b.inspect_path)
    assert rebuilt["ok"] is True
    assert rebuilt["protection_recovered"] >= 1
    rebuilt_entry = library_b.entry(
        imported["asset_id"], imported["version"]
    )["entry"]
    assert rebuilt_entry["title"] == protection_module.NEUTRAL_IMPORT_TITLE
    assert rebuilt_entry["summary"] == ""
    assert rebuilt_entry["keywords"] == []
    assert SENSITIVE[0] not in index_text(library_b)
    assert SENSITIVE[1] not in index_text(library_b)
    assert SENSITIVE[2] not in index_text(library_b)
    assert service_b.read_protected(
        imported["asset_id"],
        version=imported["version"],
        recovery_code=recovery,
    )["ok"] is True


def test_import_three_slots_and_explicit_unknown_slot(tmp_path):
    library, store, service = make(tmp_path)
    authored = authoring_from_draft(draft("1.0"), language="zh", now=NOW)
    authored_json = tmp_path / "three-authored.json"
    authored_json.write_text(
        json.dumps(authored["authored"], ensure_ascii=False), encoding="utf-8"
    )
    normal = tmp_path / "three-normal.kdna"
    assert kdna_native.create(str(authored_json), str(normal))["ok"] is True
    manifest = _native_manifest(normal)
    alpha = protection_module._token()
    recovery = protection_module._recovery_code()
    extra = protection_module._token()
    protected = tmp_path / "three-protected.kdna"
    created = service._run_host({
        "op": "create",
        "input": str(normal),
        "output": str(protected),
        "asset_uid": manifest["asset_uid"],
        "slots": [
            {"slot": "alpha", "kdf_profile": "scrypt-sha256", "password": alpha},
            {"slot": "recovery", "kdf_profile": "scrypt-sha256", "password": recovery},
            {"slot": "extra", "kdf_profile": "scrypt-sha256", "password": extra},
        ],
    })
    assert created["ok"] is True, created

    library_b, store_b, service_b = make(tmp_path / "three")
    inspected = service_b.inspect_protected(str(protected))
    assert [row["slot"] for row in inspected["slots"]] == [
        "alpha", "recovery", "extra"
    ]
    imported = service_b.import_protected(
        str(protected), recovery_code=extra, slot_index=2, visibility="hidden"
    )
    assert imported["ok"] is True, imported
    assert imported["entry"]["protection"]["slots"] == [
        {"index": 0, "slot": "alpha", "kdf_profile": "scrypt-sha256"},
        {"index": 1, "slot": "recovery", "kdf_profile": "scrypt-sha256"},
        {"index": 2, "slot": "extra", "kdf_profile": "scrypt-sha256"},
    ]
    assert imported["entry"]["protection"]["recovery_slot_index"] == 2
    read = service_b.read_protected(
        imported["asset_id"],
        version=imported["version"],
        recovery_code=extra,
    )
    assert read["ok"] is True
    assert read["slot_index"] == 2
    revised = service_b.revise_personal(
        draft("1.0.1"),
        asset_id=imported["asset_id"],
        base_version=imported["version"],
        language="zh",
        recovery_code=extra,
        now=REV_NOW,
    )
    assert revised["ok"] is True, revised
    assert [row["slot"] for row in revised["slots"]] == ["recovery"]
    assert service_b.read_protected(
        imported["asset_id"],
        version=revised["version"],
        recovery_code=extra,
    )["ok"] is True
    bound = service_b.bind_device(
        imported["asset_id"],
        imported["version"],
        recovery_code=extra,
        now="2026-10-20T02:00:00Z",
    )
    assert bound["ok"] is True, bound
    assert service_b.read_protected(
        imported["asset_id"], version=bound["version"]
    )["ok"] is True
    assert service_b.read_protected(
        imported["asset_id"], version=bound["version"], recovery_code=extra
    )["ok"] is True


def test_import_recovery_only_slot_zero_and_wrong_code_no_install(tmp_path):
    library, store, service = make(tmp_path)
    created = service.create_personal(
        draft("1.0"), language="zh", recovery=True, now=NOW
    )
    asset_id, version = created["asset_id"], created["version"]
    code = created["recovery_code"]
    recovery_only = service.revise_personal(
        draft("1.0.1"),
        asset_id=asset_id,
        base_version=version,
        language="zh",
        recovery_code=code,
        use_device_key=False,
        now=REV_NOW,
    )
    assert recovery_only["ok"] is True, recovery_only
    assert [row["slot"] for row in recovery_only["slots"]] == ["recovery"]
    source = library.root / recovery_only["entry"]["file"]
    assert manifest_of(source)["payload"]["encrypted"] is True

    library_b, store_b, service_b = make(tmp_path / "recovery-only")
    inspected = service_b.inspect_protected(str(source))
    assert [row["index"] for row in inspected["slots"]] == [0]
    imported = service_b.import_protected(
        str(source), recovery_code=code, visibility="hidden"
    )
    assert imported["ok"] is True, imported
    assert imported["entry"]["protection"]["slots"] == [
        {"index": 0, "slot": "recovery", "kdf_profile": "scrypt-sha256"}
    ]
    read = service_b.read_protected(
        imported["asset_id"], version=imported["version"], recovery_code=code
    )
    assert read["ok"] is True
    assert read["slot_index"] == 0


def test_replace_recovery_uses_device_key_and_invalidates_old_code(tmp_path):
    library, store, service = make(tmp_path)
    created = service.create_personal(
        draft("1.0"), language="zh", recovery=True, now=NOW
    )
    asset_id, version = created["asset_id"], created["version"]
    old_code = created["recovery_code"]
    base_path = library.root / created["entry"]["file"]
    original = base_path.read_bytes()

    replaced = service.replace_recovery(asset_id, version, now=REV_NOW)
    assert replaced["ok"] is True, replaced
    new_version, new_code = replaced["version"], replaced["recovery_code"]
    assert new_version == "1.0.1"
    assert new_code and new_code != old_code
    assert service.read_protected(asset_id, version=new_version)["ok"] is True
    assert service.read_protected(
        asset_id, version=new_version, recovery_code=new_code
    )["ok"] is True
    stale = service.read_protected(
        asset_id, version=new_version, recovery_code=old_code
    )
    assert stale["ok"] is False
    assert stale["code"] == "KDNA_PROTECTION_AUTHENTICATION_FAILED"
    assert base_path.read_bytes() == original
    assert new_code not in index_text(library)
    assert "producer_evidence" in replaced["entry"]["protection"]
    assert "last_read" in replaced["entry"]["protection"]

    fresh_store = FakeKeyStore()
    fresh = KdnaProtectionService(
        library, key_store=fresh_store, work_root=tmp_path / "fresh-work"
    )
    denied = fresh.replace_recovery(asset_id, version, now=REV_NOW)
    assert denied["ok"] is False
    assert denied["code"] == "KDNA_PROTECTION_DEVICE_KEY_REQUIRED"
    assert [
        row["version"] for row in library.assets(include_hidden=True)
        if row["asset_id"] == asset_id
    ] == [version, new_version]


def test_add_recovery_one_slot_and_already_present(tmp_path):
    library, store, service = make(tmp_path)
    created = service.create_personal(
        draft("1.0"), language="zh", recovery=False, now=NOW
    )
    asset_id, version = created["asset_id"], created["version"]
    base_path = library.root / created["entry"]["file"]
    original = base_path.read_bytes()

    added = service.add_recovery(asset_id, version, now=REV_NOW)
    assert added["ok"] is True, added
    assert [row["slot"] for row in added["slots"]] == ["device", "recovery"]
    assert service.read_protected(asset_id, version=added["version"])["ok"] is True
    assert service.read_protected(
        asset_id, version=added["version"], recovery_code=added["recovery_code"]
    )["ok"] is True
    assert base_path.read_bytes() == original

    again = service.add_recovery(asset_id, added["version"])
    assert again["ok"] is False
    assert again["code"] == "KDNA_PROTECTION_RECOVERY_ALREADY_PRESENT"


def test_bind_device_on_new_device_and_bind_guards(tmp_path):
    library, store, service = make(tmp_path)
    created = service.create_personal(
        draft("1.0"), language="zh", recovery=True, now=NOW
    )
    asset_id, version = created["asset_id"], created["version"]
    code = created["recovery_code"]
    base_path = library.root / created["entry"]["file"]
    original = base_path.read_bytes()

    new_store = FakeKeyStore()
    new_service = KdnaProtectionService(
        library, key_store=new_store, work_root=tmp_path / "new-device-work"
    )
    bound = new_service.bind_device(
        asset_id, version, recovery_code=code, now=REV_NOW
    )
    assert bound["ok"] is True, bound
    new_version = bound["version"]
    assert [row["slot"] for row in bound["slots"]] == ["device", "recovery"]
    assert key_for(new_store, asset_id, new_version)
    assert new_service.read_protected(asset_id, version=new_version)["ok"] is True
    assert new_service.read_protected(
        asset_id, version=new_version, recovery_code=code
    )["ok"] is True
    assert bound["entry"]["protection"]["key_ref"]["account"].endswith(
        f"{new_version}:slot0"
    )
    assert base_path.read_bytes() == original
    assert "recovery_code" not in bound

    already = new_service.bind_device(
        asset_id, new_version, recovery_code=code
    )
    assert already["ok"] is False
    assert already["code"] == "KDNA_PROTECTION_DEVICE_ALREADY_BOUND"

    no_code = new_service.bind_device(asset_id, version, recovery_code="")
    assert no_code["ok"] is False
    assert no_code["input_error"] is True

    one_slot = service.create_personal(
        draft("2.0"), language="zh", recovery=False, now=NOW
    )
    no_recovery = new_service.bind_device(
        one_slot["asset_id"], one_slot["version"], recovery_code=code
    )
    assert no_recovery["ok"] is False
    assert no_recovery["code"] == "KDNA_PROTECTION_NO_RECOVERY_SLOT"


def test_rekey_skips_existing_version_and_keeps_original(tmp_path):
    library, store, service = make(tmp_path)
    created = service.create_personal(
        draft("1.0"), language="zh", recovery=True, now=NOW
    )
    asset_id, version = created["asset_id"], created["version"]
    code = created["recovery_code"]
    revised = service.revise_personal(
        draft("1.0.1"),
        asset_id=asset_id,
        base_version=version,
        language="zh",
        recovery_code=code,
        now=REV_NOW,
    )
    assert revised["ok"] is True, revised
    base_path = library.root / created["entry"]["file"]
    original = base_path.read_bytes()
    replaced = service.replace_recovery(asset_id, version, now="2026-10-20T02:00:00Z")
    assert replaced["ok"] is True, replaced
    assert replaced["version"] == "1.0.2"
    assert base_path.read_bytes() == original


def test_index_evidence_cold_reopen_and_reindex(tmp_path):
    library, store, service = make(tmp_path)
    created = service.create_personal(
        draft("1.0"), language="zh", recovery=True, now=NOW
    )
    asset_id, version = created["asset_id"], created["version"]
    code = created["recovery_code"]
    entry = library.entry(asset_id, version)["entry"]
    protection = entry["protection"]
    assert protection["inspect"]["source"] == "install_read"
    assert protection["inspect"]["A"].startswith("sha256:")
    assert protection["last_read"]["source"] == "install_read"
    assert protection["last_read"]["slot_index"] == 0
    assert protection["last_read"]["plaintext_digest"].startswith("sha256:")
    assert protection["last_read"]["receipt"]["receipt_id"]
    assert protection["last_read"]["protection_receipt"]["plaintext_digest"] == (
        protection["last_read"]["plaintext_digest"]
    )
    assert all("password" not in row for row in protection["inspect"]["slots"])
    assert_no_forbidden_keys(entry)
    assert_no_forbidden_keys(created)

    cold = KdnaLibrary(library.root)
    cold_entry = cold.entry(asset_id, version)["entry"]
    assert cold_entry["protection"]["last_read"]["receipt_id"] == (
        protection["last_read"]["receipt_id"]
    )

    read = service.read_protected(
        asset_id, version=version, mode="catalog", recovery_code=code
    )
    assert read["ok"] is True
    updated = library.entry(asset_id, version)["entry"]["protection"]["last_read"]
    assert updated["source"] == "protected_read"
    assert updated["slot_index"] == 1

    preserved = library.reindex()
    assert preserved["ok"] is True
    assert library.entry(asset_id, version)["entry"]["protection"]["last_read"] == updated

    (library.root / "library.json").unlink()
    rebuilt = library.reindex(protection_inspector=service.inspect_path)
    assert rebuilt["ok"] is True
    assert rebuilt["protection_recovered"] == 1
    rebuilt_entry = library.entry(asset_id, version)["entry"]
    assert rebuilt_entry["protected"] is True
    assert rebuilt_entry["visibility"] == "hidden"
    assert [row["slot"] for row in rebuilt_entry["protection"]["slots"]] == [
        "device", "recovery"
    ]
    assert "last_read" not in rebuilt_entry["protection"]
    assert rebuilt_entry["protection_recovery_required"] is True
    assert service.read_protected(
        asset_id, version=version, recovery_code=code
    )["ok"] is True

    (library.root / "library.json").unlink()
    fallback = library.reindex()
    assert fallback["ok"] is True
    fallback_entry = library.entry(asset_id, version)["entry"]
    assert fallback_entry["protected"] is True
    assert fallback_entry["protection"] is None
    assert fallback_entry["protection_recovery_required"] is True
    assert fallback_entry["visibility"] == "hidden"
    explicit = service.read_protected(
        asset_id, version=version, recovery_code=code, slot_index=1
    )
    assert explicit["ok"] is True

    asset_path = library.root / fallback_entry["file"]
    repaired = service.import_protected(
        str(asset_path), recovery_code=code, visibility="hidden"
    )
    assert repaired["ok"] is True
    assert repaired["already_present"] is True
    repaired_entry = library.entry(asset_id, version)["entry"]
    assert [row["slot"] for row in repaired_entry["protection"]["slots"]] == [
        "device", "recovery"
    ]
    assert "protection_recovery_required" not in repaired_entry
    assert service.read_protected(
        asset_id, version=version, recovery_code=code
    )["ok"] is True


@pytest.mark.parametrize(
    "field,value,code",
    [
        ("asset_id", "../../evil", "KDNA_PROTECTION_ASSET_ID_INVALID"),
        ("asset_id", "asset:work:not-a-uuid", "KDNA_PROTECTION_ASSET_ID_INVALID"),
        ("asset_id", "", "KDNA_PROTECTION_ASSET_ID_INVALID"),
        ("asset_id", 123, "KDNA_PROTECTION_ASSET_ID_INVALID"),
        ("recovery", "yes", "KDNA_PROTECTION_BOOLEAN_INVALID"),
        ("recovery", 1, "KDNA_PROTECTION_BOOLEAN_INVALID"),
        ("kdf_profile", "bad-kdf", "KDNA_PROTECTION_KDF_INVALID"),
        ("visibility", "hidden-ish", "KDNA_PROTECTION_VISIBILITY_INVALID"),
        ("label", 123, "KDNA_PROTECTION_LABEL_INVALID"),
        ("label", "a" * 201, "KDNA_PROTECTION_LABEL_INVALID"),
    ],
)
def test_create_input_validation_has_no_side_effects(
    tmp_path, field, value, code
):
    library, store, service = make(tmp_path)
    kwargs = {"language": "zh", "now": NOW}
    kwargs[field] = value
    result = service.create_personal(draft("1.0"), **kwargs)
    assert result["ok"] is False
    assert result["code"] == code
    assert result["input_error"] is True
    assert result["field"] == field
    assert library.assets(include_hidden=True) == []
    assert store.values == {}
    assert list((tmp_path / "work").iterdir()) == []


def test_create_personal_label_is_plaintext_index_metadata_only(tmp_path):
    library, store, service = make(tmp_path)
    labeled = service.create_personal(
        draft("1.0"), language="zh", recovery=True, label="我的第一份判断", now=NOW
    )
    assert labeled["ok"] is True, labeled
    entry = labeled["entry"]
    assert entry["label"] == "我的第一份判断"
    assert entry["title"] == PROTECTED_NEUTRAL_TITLE
    text = index_text(library)
    assert "我的第一份判断" in text
    assert labeled["version"] in text


@pytest.mark.parametrize(
    "updates,code,field",
    [
        ({"budget": 0}, "KDNA_PROTECTION_BUDGET_INVALID", "budget"),
        ({"budget": -1}, "KDNA_PROTECTION_BUDGET_INVALID", "budget"),
        ({"budget": 1_000_001}, "KDNA_PROTECTION_BUDGET_INVALID", "budget"),
        ({"budget": True}, "KDNA_PROTECTION_BUDGET_INVALID", "budget"),
        ({"budget": "1000"}, "KDNA_PROTECTION_BUDGET_INVALID", "budget"),
        ({"mode": "bogus"}, "KDNA_PROTECTION_MODE_INVALID", "mode"),
        ({"mode": "exact_selection", "selection": {"asset_id": "x"}},
         "KDNA_PROTECTION_SELECTION_INVALID", "selection"),
        ({"mode": "catalog", "selection": {
            "asset_id": "a", "asset_version": "1", "judgment_ids": ["a"]}},
         "KDNA_PROTECTION_SELECTION_INVALID", "selection"),
        ({"slot_index": "x"}, "KDNA_PROTECTION_SLOT_INDEX_INVALID", "slot_index"),
        ({"slot_index": -1}, "KDNA_PROTECTION_SLOT_INDEX_INVALID", "slot_index"),
        ({"slot_index": 16}, "KDNA_PROTECTION_SLOT_INDEX_INVALID", "slot_index"),
        ({"slot_index": 2}, "KDNA_PROTECTION_SLOT_INDEX_INVALID", "slot_index"),
        ({"slot_index": True}, "KDNA_PROTECTION_SLOT_INDEX_INVALID", "slot_index"),
        ({"password": ""}, "KDNA_PROTECTION_CREDENTIAL_INVALID", "password"),
        ({"password": 123}, "KDNA_PROTECTION_CREDENTIAL_INVALID", "password"),
        ({"password": "a" * 1025}, "KDNA_PROTECTION_CREDENTIAL_INVALID", "password"),
        ({"recovery_code": ""}, "KDNA_PROTECTION_CREDENTIAL_INVALID", "recovery_code"),
        ({"recovery_code": 123}, "KDNA_PROTECTION_CREDENTIAL_INVALID", "recovery_code"),
        ({"version": ""}, "KDNA_PROTECTION_VERSION_INVALID", "version"),
        ({"version": 123}, "KDNA_PROTECTION_VERSION_INVALID", "version"),
        ({"budget": None}, "KDNA_PROTECTION_BUDGET_INVALID", "budget"),
        (
            {"password": "x", "recovery_code": "y"},
            "KDNA_PROTECTION_CREDENTIAL_INVALID",
            "credential",
        ),
    ],
)
def test_read_input_validation_has_no_side_effects(
    tmp_path, updates, code, field
):
    library, store, service = make(tmp_path)
    created = service.create_personal(
        draft("1.0"), language="zh", recovery=True, now=NOW
    )
    before_index = index_text(library)
    args = {
        "asset_id": created["asset_id"],
        "version": created["version"],
        "mode": "catalog",
    }
    args.update(updates)
    result = service.read_protected(**args)
    assert result["ok"] is False
    assert result["code"] == code
    assert result["input_error"] is True
    assert result["field"] == field
    assert index_text(library) == before_index
    assert list((tmp_path / "work").iterdir()) == []


def test_revise_and_import_input_validation(tmp_path):
    library, store, service = make(tmp_path)
    created = service.create_personal(
        draft("1.0"), language="zh", recovery=True, now=NOW
    )
    asset_id, version = created["asset_id"], created["version"]
    bad = service.revise_personal(
        draft("1.0.1"),
        asset_id=asset_id,
        base_version=version,
        language="zh",
        use_device_key="false",
    )
    assert bad["ok"] is False
    assert bad["input_error"] is True
    assert bad["code"] == "KDNA_PROTECTION_BOOLEAN_INVALID"
    assert [
        row["version"] for row in library.assets(include_hidden=True)
        if row["asset_id"] == asset_id
    ] == [version]

    relative = service.inspect_protected("relative.kdna")
    assert relative["ok"] is False and relative["input_error"] is True
    missing = service.import_protected(
        str(tmp_path / "missing.kdna"), recovery_code="x"
    )
    assert missing["ok"] is False and missing["input_error"] is True
    valid_path = library.root / created["entry"]["file"]
    too_long_label = service.import_protected(
        str(valid_path),
        recovery_code=created["recovery_code"],
        label="a" * 201,
    )
    assert too_long_label["ok"] is False and too_long_label["input_error"] is True
    assert too_long_label["code"] == "KDNA_PROTECTION_LABEL_INVALID"
    assert too_long_label["field"] == "label"
    assert [
        row["version"] for row in library.assets(include_hidden=True)
        if row["asset_id"] == asset_id
    ] == [version]
    assert list((tmp_path / "work").iterdir()) == []


def test_revision_records_producer_evidence_until_a_read(tmp_path):
    library, store, service = make(tmp_path)
    created = service.create_personal(
        draft("1.0"), language="zh", recovery=True, now=NOW
    )
    asset_id, version = created["asset_id"], created["version"]
    code = created["recovery_code"]
    revised = service.revise_personal(
        draft("1.0.1"),
        asset_id=asset_id,
        base_version=version,
        language="zh",
        recovery_code=code,
        now=REV_NOW,
    )
    assert revised["ok"] is True, revised
    protection = revised["entry"]["protection"]
    assert "producer_evidence" in protection
    assert protection["producer_evidence"]["A"].startswith("sha256:")
    assert protection["producer_evidence"]["plaintext_digest"].startswith("sha256:")
    assert "last_read" not in protection
    read = service.read_protected(
        asset_id, version="1.0.1", recovery_code=code
    )
    assert read["ok"] is True
    protection = library.entry(asset_id, "1.0.1")["entry"]["protection"]
    assert "last_read" in protection
    assert protection["last_read"]["source"] == "protected_read"


def test_route_validation_is_400_not_500_and_inspect_is_safe(tmp_path, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from coworker.server import library_routes

    monkeypatch.setenv("COWORKER_LIBRARY_DIR", str(tmp_path / "library"))
    monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path / "state"))
    store = FakeKeyStore()
    monkeypatch.setattr(protection_module, "_default_key_store", lambda: store)
    app = FastAPI()
    library_routes.register_library_routes(app, None)
    client = TestClient(app, raise_server_exceptions=False)

    cases = [
        ("/v1/library/protected-create", {
            "draft": draft("1.0"), "language": "zh", "asset_id": "../../evil",
        }, "KDNA_PROTECTION_ASSET_ID_INVALID"),
        ("/v1/library/protected-create", {
            "draft": draft("1.0"), "language": "zh", "recovery": "yes",
        }, "KDNA_PROTECTION_BOOLEAN_INVALID"),
        ("/v1/library/protected-read", {
            "asset_id": "asset:work:" + str(uuid.uuid4()), "budget": 10**12,
        }, "KDNA_PROTECTION_BUDGET_INVALID"),
        ("/v1/library/protected-read", {
            "asset_id": "asset:work:" + str(uuid.uuid4()), "mode": "bogus",
        }, "KDNA_PROTECTION_MODE_INVALID"),
        ("/v1/library/protected-inspect", {
            "path": "relative.kdna",
        }, "KDNA_PROTECTION_PATH_INVALID"),
        ("/v1/library/protected-import", {
            "path": "relative.kdna", "recovery_code": "x",
        }, "KDNA_PROTECTION_PATH_INVALID"),
    ]
    for url, body, code in cases:
        response = client.post(url, json=body)
        assert response.status_code == 400, (url, response.status_code, response.text)
        assert response.json()["code"] == code
        assert "input_error" not in response.json()

    created = client.post(
        "/v1/library/protected-create",
        json={"draft": draft("1.0"), "language": "zh"},
    ).json()
    assert created["ok"] is True
    assert created["recovery_code"]
    asset_id, version = created["asset_id"], created["version"]
    file = Path(os.environ["COWORKER_LIBRARY_DIR"]) / created["entry"]["file"]
    inspected = client.post(
        "/v1/library/protected-inspect", json={"path": str(file)}
    )
    assert inspected.status_code == 200
    payload = inspected.json()
    assert payload["ok"] is True
    assert set(payload) == {
        "ok", "operation", "protected", "manifest", "digests", "slots",
        "has_recovery",
    }
    assert "title" not in json.dumps(payload)
    assert "summary" not in json.dumps(payload)

    library_file = Path(os.environ["COWORKER_LIBRARY_DIR"]) / "library.json"
    library_file.unlink()
    rebuilt = client.post("/v1/library/reindex").json()
    assert rebuilt["ok"] is True
    assert rebuilt["protection_recovered"] == 1
    rebuilt_entry = client.get(
        "/v1/library/assets?include_hidden=true"
    ).json()["assets"][0]
    assert rebuilt_entry["protection_recovery_required"] is True

    huge = client.post(
        "/v1/library/protected-read",
        json={"asset_id": asset_id, "version": version, "budget": 10**12},
    )
    assert huge.status_code == 400
    assert huge.json()["code"] == "KDNA_PROTECTION_BUDGET_INVALID"
    slot = client.post(
        "/v1/library/protected-read",
        json={"asset_id": asset_id, "version": version, "slot_index": "x"},
    )
    assert slot.status_code == 400
    assert slot.json()["code"] == "KDNA_PROTECTION_SLOT_INDEX_INVALID"
    revise = client.post(
        "/v1/library/protected-revise",
        json={
            "draft": draft("1.0.1"), "asset_id": asset_id,
            "base_version": version, "language": "zh",
            "use_device_key": "false",
        },
    )
    assert revise.status_code == 400
    assert revise.json()["code"] == "KDNA_PROTECTION_BOOLEAN_INVALID"


def test_node_resolution_explicit_bundled_and_frozen(tmp_path, monkeypatch):
    node = shutil.which("node")
    assert node
    empty_bin = tmp_path / "empty-bin"
    empty_bin.mkdir()
    monkeypatch.setenv("COWORKER_KDNA_NODE", node)
    monkeypatch.setenv("PATH", str(empty_bin))
    binding = kdna_native.resolve_cli()
    assert binding["node"] == node
    assert binding["node_source"] == "env"
    assert shutil.which("node") is None

    monkeypatch.delenv("COWORKER_KDNA_NODE")
    node_name = "node.exe" if os.name == "nt" else "node"
    bundled = tmp_path / "native" / "bin" / node_name
    bundled.parent.mkdir(parents=True)
    bundled.symlink_to(node)
    monkeypatch.setattr(
        kdna_native, "DEFAULT_NODE_CANDIDATES", (bundled,)
    )
    binding = kdna_native.resolve_cli()
    assert binding["node_source"] == "bundled"

    monkeypatch.setattr(kdna_native, "DEFAULT_NODE_CANDIDATES", (tmp_path / "none",))
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path / "meipass"), raising=False)
    try:
        assert kdna_native.native_root() == tmp_path / "meipass" / "kdna-native"
        with pytest.raises(kdna_native.KdnaNativeError) as exc:
            kdna_native.resolve_cli()
        assert exc.value.code == "KDNA_NODE_UNAVAILABLE"
    finally:
        monkeypatch.setattr(sys, "frozen", False, raising=False)

    monkeypatch.setenv("COWORKER_KDNA_NODE", str(tmp_path / "missing-node"))
    with pytest.raises(kdna_native.KdnaNativeError) as exc:
        kdna_native.resolve_cli()
    assert exc.value.code == "KDNA_NODE_UNAVAILABLE"


def _oversized_container(path: Path) -> None:
    """A structurally parseable container whose public manifest exceeds the cap."""
    manifest = b"x" * (MAX_MANIFEST_BYTES + 1)
    with zipfile.ZipFile(path, "w", zipfile.ZIP_STORED) as container:
        container.writestr("mimetype", b"application/vnd.kdna.asset")
        container.writestr("kdna.json", manifest)
        container.writestr("payload.kdnab", b"not-an-envelope")


def test_oversized_manifest_is_rejected_without_install_or_plaintext(tmp_path):
    library, store, service = make(tmp_path)
    huge = tmp_path / "huge.kdna"
    _oversized_container(huge)
    assert _native_manifest(huge) == {}

    inspected = service.inspect_protected(str(huge))
    assert inspected["ok"] is False
    assert inspected["code"] == "KDNA_PROTECTION_INSPECT_UNSUPPORTED"
    assert not (library.root / "library.json").exists()
    assert not (library.root / "assets").exists()

    imported = service.import_protected(str(huge), recovery_code="A" * 24)
    assert imported["ok"] is False
    assert imported["code"] == "KDNA_PROTECTION_INSPECT_UNSUPPORTED"
    assert not (library.root / "library.json").exists()
    assert not (library.root / "assets").exists()
    assert not (tmp_path / "work").exists() or list((tmp_path / "work").iterdir()) == []


def test_host_inspect_enforces_manifest_cap(tmp_path):
    library, store, service = make(tmp_path)
    huge = tmp_path / "huge-host.kdna"
    _oversized_container(huge)
    result = service._run_host({"op": "inspect", "input": str(huge)})
    assert result["ok"] is False
    assert result["code"] == "KDNA_PROTECTION_MANIFEST_TOO_LARGE"
    assert not (library.root / "library.json").exists()


@pytest.mark.parametrize(
    "value",
    [
        "../evil", "..", ".", "a/b", "a\\b", "", "a" * 65, "a\x00b", 123, True,
    ],
)
def test_safe_version_policy_rejects_unsafe_values(value):
    assert _safe_version(value) == (None, "KDNA_LIBRARY_VERSION_INVALID")


def test_safe_version_policy_accepts_release_coordinates():
    assert _safe_version(None) == ("0.0.0", None)
    assert _safe_version("1.0") == ("1.0", None)
    assert _safe_version("1.0.0-rc.1") == ("1.0.0-rc.1", None)


def test_unsafe_version_never_reaches_a_destination_or_index(tmp_path, monkeypatch):
    source_library, store, service = make(tmp_path / "source")
    created = service.create_personal(
        draft("1.0"), language="zh", recovery=True, now=NOW
    )
    path = source_library.root / created["entry"]["file"]
    manifest = manifest_of(path)
    manifest["version"] = "../evil"

    destination = KdnaLibrary(tmp_path / "protected-destination")
    protected = destination.install_protected(
        str(path), manifest=manifest, read_result=None
    )
    assert protected["ok"] is False
    assert protected["code"] == "KDNA_LIBRARY_VERSION_INVALID"
    assert not (destination.root / "assets").exists()
    assert not (destination.root / "library.json").exists()

    normal = tmp_path / "normal.kdna"
    normal.write_bytes(b"not-a-container")
    normal_library = KdnaLibrary(tmp_path / "normal-destination")
    monkeypatch.setattr(
        normal_library,
        "_probe_asset",
        lambda *args, **kwargs: {
            "ok": True,
            "manifest": {
                "asset_id": str(uuid.uuid4()),
                "version": "..\\evil",
            },
        },
    )
    installed = normal_library.install(str(normal))
    assert installed["ok"] is False
    assert installed["code"] == "KDNA_LIBRARY_VERSION_INVALID"
    assert not (normal_library.root / "assets").exists()
    assert not (normal_library.root / "library.json").exists()


@pytest.mark.skipif(
    os.environ.get("KDNA_CLEAN_ENV_PROBE") != "1",
    reason="set KDNA_CLEAN_ENV_PROBE=1 to stage the 156MB runtime and run the clean-env probe",
)
def test_clean_env_staged_runtime_create_read(tmp_path):
    # The hoisted F0 cold install is the layout the packaged build actually
    # consumes: <root>/node_modules/@aikdna/kdna-cli with core/read beside it.
    cli_root = Path(os.environ.get("KDNA_CLEAN_ENV_CLI_ROOT", ""))
    if not (cli_root / "src" / "cli.js").is_file():
        pytest.skip(
            "KDNA_CLEAN_ENV_CLI_ROOT must point at the installed "
            "node_modules/@aikdna/kdna-cli package"
        )
    node = Path(os.environ.get("KDNA_CLEAN_ENV_NODE") or shutil.which("node") or "")
    assert node.is_file()
    archive = Path(os.environ.get("KDNA_CLEAN_ENV_NODE_ARCHIVE", ""))
    if not archive.is_file():
        pytest.skip("KDNA_CLEAN_ENV_NODE_ARCHIVE must point at the official Node archive")
    stage = tmp_path / "native"
    run = subprocess.run(
        [
            str(Path(sys.executable)),
            str(REPO / "packaging" / "stage_kdna_native.py"),
            "--cli-root", str(cli_root),
            "--node", str(node),
            "--node-archive", str(archive),
            "--out", str(stage),
        ],
        capture_output=True,
        text=True,
        timeout=600,
    )
    assert run.returncode == 0, run.stderr[-2000:] + run.stdout[-2000:]
    assert (stage / "manifest.json").is_file()
    manifest = json.loads((stage / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["pins_verified"] is True
    assert manifest["node_archive_verified"] is True

    probe = tmp_path / "probe.py"
    probe.write_text(
        "import json, shutil, tempfile\n"
        "from pathlib import Path\n"
        "from coworker.tools.kdna_library import KdnaLibrary\n"
        "from coworker.tools.kdna_protection import KdnaProtectionService, InMemoryKeyStore\n"
        "base = Path(tempfile.mkdtemp())\n"
        "lib = KdnaLibrary(base / 'library')\n"
        "svc = KdnaProtectionService(lib, key_store=InMemoryKeyStore(), work_root=base / 'work')\n"
        "draft = {'id':'clean','title':'T','summary':'S.','relation':'mine','version':'1.0',"
        "'issues':[{'id':'a','question':'Q?','judgment':'J.','why':'W.',"
        "'conditions':'C','source':'S'}]}\n"
        "created = svc.create_personal(draft, language='zh', recovery=True)\n"
        "read = svc.read_protected(created['asset_id'], version=created['version'],"
        " recovery_code=created['recovery_code'])\n"
        "revised = svc.revise_personal(dict(draft, version='1.0.1'),"
        " asset_id=created['asset_id'], base_version=created['version'],"
        " language='zh', recovery_code=created['recovery_code'])\n"
        "read2 = svc.read_protected(created['asset_id'],"
        " version=revised.get('version', ''),"
        " recovery_code=created['recovery_code'])\n"
        "print('clean-ok', bool(created.get('ok') and read.get('ok')"
        " and revised.get('ok') and read2.get('ok')"
        " and shutil.which('node') is None))\n",
        encoding="utf-8",
    )
    staged_node = stage / "bin" / ("node.exe" if os.name == "nt" else "node")
    env = {
        "PATH": "/usr/bin:/bin",
        "HOME": str(tmp_path / "home"),
        "LANG": "C.UTF-8",
        "PYTHONPATH": str(REPO),
        "COWORKER_KDNA_CLI_JS": str(
            stage / "node_modules" / "@aikdna" / "kdna-cli" / "src" / "cli.js"
        ),
        "COWORKER_KDNA_NODE": str(staged_node),
    }
    (tmp_path / "home").mkdir()
    result = subprocess.run(
        [sys.executable, str(probe)],
        capture_output=True,
        text=True,
        env=env,
        timeout=300,
    )
    assert result.returncode == 0, result.stderr[-2000:]
    assert "clean-ok True" in result.stdout
