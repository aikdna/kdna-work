"""F4-2a — protected personal judgment lifecycle (backend only).

The tests exercise the fixed native CLI trio and the Node protection host. They
write only to pytest temporary roots; the production Keychain is never touched
(the service takes an in-memory key store).

Covered boundaries: neutral plaintext metadata, 0700/0600 temporary files and
startup cleanup, create rollback order, Keychain failure, install failure,
deletion failure, one-slot and two-slot reads/revisions, wrong key/code,
recovery-only revisions, hide/restore, uninstall/clean refusal, protected
normalization, public CLI rejection, task-selection rejection and route
include_hidden/dispatch behavior.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import stat
import subprocess
import uuid
import zipfile
from pathlib import Path

import pytest

from coworker.tools import kdna_native, kdna_protection
from coworker.tools.kdna_library import KdnaLibrary
from coworker.tools.kdna_protection import (
    SERVICE,
    InMemoryKeyStore,
    KdnaProtectionService,
)
from coworker.task_judgment import (
    KdnaTaskBindingError,
    build_selected_binding,
    verify_selected,
)

REAL_CLI = os.environ.get(kdna_native.ENV_CLI_JS)
LEGACY_CLI = os.environ.get("KDNA_NATIVE_LEGACY_CLI_JS")
pytestmark = pytest.mark.skipif(
    not REAL_CLI, reason="protection tests require COWORKER_KDNA_CLI_JS"
)

NOW = "2026-10-20T00:00:00Z"
REV_NOW = "2026-10-20T01:00:00Z"
SENSITIVE = (
    "SENSITIVE-TITLE-7f1",
    "SENSITIVE-SUMMARY-7f1",
    "SENSITIVE-DRAFT-ID-7f1",
    "SENSITIVE-QUESTION-7f1",
    "SENSITIVE-JUDGMENT-7f1",
    "SENSITIVE-WHY-7f1",
    "SENSITIVE-SOURCE-7f1",
    "SENSITIVE-NOTE-7f1",
)


class FakeKeyStore(InMemoryKeyStore):
    """In-memory store with explicit failure switches (never a server default)."""

    def __init__(self) -> None:
        super().__init__()
        self.fail_set = False
        self.fail_get = False
        self.fail_delete = False

    def get(self, service: str, account: str):
        if self.fail_get:
            raise RuntimeError("synthetic get failure")
        return super().get(service, account)

    def set(self, service: str, account: str, value: str) -> None:
        if self.fail_set:
            raise RuntimeError("synthetic set failure")
        super().set(service, account, value)

    def delete(self, service: str, account: str) -> None:
        if self.fail_delete:
            raise RuntimeError("synthetic delete failure")
        super().delete(service, account)


def make(tmp_path: Path):
    library = KdnaLibrary(tmp_path / "library")
    store = FakeKeyStore()
    service = KdnaProtectionService(
        library, key_store=store, work_root=tmp_path / "work"
    )
    return library, store, service


def draft(version: str = "1.0", *, sensitive: bool = True) -> dict:
    if sensitive:
        return {
            "id": SENSITIVE[2],
            "title": SENSITIVE[0],
            "summary": SENSITIVE[1],
            "domain": "SENSITIVE-DOMAIN-7f1",
            "relation": "mine",
            "version": version,
            "issues": [{
                "id": "a",
                "question": SENSITIVE[3],
                "judgment": SENSITIVE[4],
                "why": SENSITIVE[5],
                "conditions": "internal",
                "source": SENSITIVE[6],
            }],
        }
    return {
        "id": "neutral-draft",
        "title": "Neutral title",
        "summary": "Neutral summary.",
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


def index_text(library: KdnaLibrary) -> str:
    return (library.root / "library.json").read_text(encoding="utf-8")


def manifest_of(path: Path) -> dict:
    with zipfile.ZipFile(path) as container:
        return json.loads(container.read("kdna.json"))


def assert_no_sentinels(text: str, extra: tuple[str, ...] = ()) -> None:
    for sentinel in (*SENSITIVE, *extra):
        if sentinel:
            assert sentinel not in text, sentinel


def key_for(store: FakeKeyStore, asset_id: str, version: str) -> str:
    value = store.get(SERVICE, f"{asset_id}@{version}:slot0")
    assert value
    return value


def test_create_neutral_metadata_permissions_and_one_slot_lifecycle(
    tmp_path, monkeypatch, caplog
):
    caplog.set_level(logging.DEBUG)
    library, store, service = make(tmp_path)
    real_create = kdna_native.create
    real_host = service._run_host

    def create_wrapper(authored_json, output, **kwargs):
        workdir = Path(authored_json).parent
        assert stat.S_IMODE(workdir.stat().st_mode) == 0o700
        assert stat.S_IMODE(Path(authored_json).stat().st_mode) == 0o600
        result = real_create(authored_json, output, **kwargs)
        assert stat.S_IMODE(Path(output).stat().st_mode) == 0o600
        return result

    def host_wrapper(request):
        result = real_host(request)
        if request.get("op") == "create" and result.get("ok"):
            output = Path(request["output"])
            assert stat.S_IMODE(output.parent.stat().st_mode) == 0o700
            assert stat.S_IMODE(output.stat().st_mode) == 0o600
        return result

    monkeypatch.setattr(kdna_protection._native, "create", create_wrapper)
    monkeypatch.setattr(service, "_run_host", host_wrapper)

    created = service.create_personal(draft("1.0"), language="zh", now=NOW)
    assert created["ok"] is True, created
    asset_id, version = created["asset_id"], created["version"]
    assert version == "1.0.0"
    entry = created["entry"]
    assert entry["protected"] is True
    assert entry["requires_decryption"] is True
    assert entry["visibility"] == "hidden"
    assert entry["title"] == kdna_protection.NEUTRAL_TITLE
    assert entry["summary"] == kdna_protection.NEUTRAL_SUMMARY
    assert entry["read_status"] == "catalog_only"
    assert entry["read_channel"] == "protected"
    assert entry["protection"]["slots"] == [
        {"index": 0, "slot": "device", "kdf_profile": "scrypt-sha256"}
    ]
    assert library.assets() == []
    assert len(library.assets(include_hidden=True)) == 1
    assert list((tmp_path / "work").iterdir()) == []

    index = index_text(library)
    assert_no_sentinels(index, (created.get("recovery_code") or "",))
    path = library.root / entry["file"]
    manifest = manifest_of(path)
    assert manifest["title"] == kdna_protection.NEUTRAL_TITLE
    assert manifest["summary"] == kdna_protection.NEUTRAL_SUMMARY
    assert manifest["history"]["statement"] == kdna_protection.NEUTRAL_HISTORY
    assert manifest["history"]["entries"] == []
    assert_no_sentinels(json.dumps(manifest, ensure_ascii=False))
    assert_no_sentinels(path.read_bytes().decode("latin-1"))
    assert stat.S_IMODE(path.stat().st_mode) == 0o600

    read = service.read_protected(asset_id, version=version, mode="catalog")
    assert read["ok"] is True, read
    assert read["kind"] == "protected_read"
    assert read["channel"] == "protected"
    assert read["protected"] is True
    assert read["status"] == "catalog_only"
    assert read["protected_snapshot"].startswith("protected-snapshot:")
    assert read["protected_receipt"]["A"].startswith("sha256:")
    assert read["digests"]["A"]["observed"].startswith("sha256:")
    assert read["plaintext_digest"].startswith("sha256:")
    assert read["read_recorded"] is True
    assert "envelope" in read and read["envelope"]["status"] == "catalog_only"

    catalog_rows = read.get("catalog") or []
    assert catalog_rows
    judgment_id = catalog_rows[0]["judgment_id"]
    exact = service.read_protected(
        asset_id,
        version=version,
        mode="exact_selection",
        selection={
            "asset_id": asset_id,
            "asset_version": version,
            "judgment_ids": [judgment_id],
        },
    )
    assert exact["ok"] is True, exact
    assert exact["status"] == "ready"
    assert exact["selection"]["judgment_ids"] == [judgment_id]
    assert exact["protected"] is True

    requires_key = library.native_read(asset_id, version, "catalog")
    assert requires_key["ok"] is False
    assert requires_key["code"] == "KDNA_PROTECTION_REQUIRES_KEY"
    public_cli = kdna_native.read(str(path), "catalog", 1_000_000)
    assert public_cli["ok"] is False
    # Without a password source, @aikdna/kdna-cli@0.47.1 fails closed with
    # KDNA_PASSWORD_REQUIRED and names the encrypted payload entry in metadata.
    assert public_cli["kind"] == "read_rejection"
    assert public_cli["status"] == "rejected"
    assert public_cli["error"] == "KDNA_PASSWORD_REQUIRED"
    assert public_cli["payload"]["action_authorized"] is False
    encrypted_entries = (
        (public_cli["payload"].get("unencrypted_manifest") or {})
        .get("protection", {})
        .get("encrypted_entries", [])
    )
    assert "payload.kdnab" in encrypted_entries

    revised = service.revise_personal(
        draft("1.0.1"),
        asset_id=asset_id,
        base_version=version,
        language="zh",
        note=SENSITIVE[7],
        now=REV_NOW,
    )
    assert revised["ok"] is True, revised
    assert [row["slot"] for row in revised["slots"]] == ["device"]
    assert hashlib.sha256(path.read_bytes()).hexdigest() == entry["sha256"].split(":", 1)[1]
    new_path = library.root / revised["entry"]["file"]
    new_manifest = manifest_of(new_path)
    assert new_manifest["title"] == kdna_protection.NEUTRAL_TITLE
    assert new_manifest["summary"] == kdna_protection.NEUTRAL_SUMMARY
    assert [row["summary"] for row in new_manifest["history"]["entries"]] == ["Revision"]
    assert_no_sentinels(json.dumps(new_manifest, ensure_ascii=False))
    assert_no_sentinels(new_path.read_bytes().decode("latin-1"))
    assert_no_sentinels(index_text(library))
    assert SENSITIVE[7] not in index_text(library)
    assert SENSITIVE[7] not in new_path.read_bytes().decode("latin-1")
    assert key_for(store, asset_id, "1.0.1")
    assert service.read_protected(asset_id, version="1.0.1")["ok"] is True
    assert_no_sentinels(caplog.text)


def test_two_slot_recovery_reads_revisions_and_slot_indexes(tmp_path):
    library, store, service = make(tmp_path)
    created = service.create_personal(
        draft("2.0"), language="zh", recovery=True, now=NOW
    )
    assert created["ok"] is True, created
    asset_id, version = created["asset_id"], created["version"]
    code = created["recovery_code"]
    assert code and len(code) == 64
    assert code not in index_text(library)
    path = library.root / created["entry"]["file"]
    assert code not in path.read_bytes().decode("latin-1")
    assert list((tmp_path / "work").iterdir()) == []
    assert [row["slot"] for row in created["slots"]] == ["device", "recovery"]

    device = key_for(store, asset_id, version)
    assert service.read_protected(asset_id, version=version)["ok"] is True
    assert service.read_protected(
        asset_id, version=version, recovery_code=code
    )["ok"] is True
    no_device = KdnaProtectionService(
        library, key_store=FakeKeyStore(), work_root=tmp_path / "work-no-device"
    )
    missing_device = no_device.read_protected(asset_id, version=version)
    assert missing_device["ok"] is False
    assert missing_device["code"] == "KDNA_PROTECTION_KEY_MISSING"
    wrong = code[:-1] + ("A" if code[-1] != "A" else "B")
    failed = service.read_protected(asset_id, version=version, recovery_code=wrong)
    assert failed["ok"] is False
    assert failed["code"] == "KDNA_PROTECTION_AUTHENTICATION_FAILED"

    other = service.create_personal(
        draft("3.0"), language="zh", now=NOW
    )
    foreign = key_for(store, other["asset_id"], other["version"])
    cross = service.read_protected(
        asset_id, version=version, password=foreign, slot_index=0
    )
    assert cross["ok"] is False
    assert cross["code"] == "KDNA_PROTECTION_AUTHENTICATION_FAILED"
    assert device != foreign

    no_code = service.revise_personal(
        draft("2.0.1"),
        asset_id=asset_id,
        base_version=version,
        language="zh",
        now=REV_NOW,
    )
    assert no_code["ok"] is False
    assert no_code["code"] == "KDNA_PROTECTION_RECOVERY_CODE_REQUIRED"

    wrong_revise = service.revise_personal(
        draft("2.0.1"),
        asset_id=asset_id,
        base_version=version,
        language="zh",
        recovery_code=wrong,
        now=REV_NOW,
    )
    assert wrong_revise["ok"] is False
    assert wrong_revise["code"] == "KDNA_PROTECTION_AUTHENTICATION_FAILED"
    assert [
        row["version"] for row in library.assets(include_hidden=True)
        if row["asset_id"] == asset_id
    ] == [version]
    assert store.get(SERVICE, f"{asset_id}@2.0.1:slot0") is None

    both = service.revise_personal(
        draft("2.0.1"),
        asset_id=asset_id,
        base_version=version,
        language="zh",
        recovery_code=code,
        now=REV_NOW,
    )
    assert both["ok"] is True, both
    assert [row["slot"] for row in both["slots"]] == ["device", "recovery"]
    assert service.read_protected(asset_id, version="2.0.1")["ok"] is True
    assert service.read_protected(
        asset_id, version="2.0.1", recovery_code=code
    )["ok"] is True

    recovered = service.revise_personal(
        draft("2.0.2"),
        asset_id=asset_id,
        base_version="2.0.1",
        language="zh",
        recovery_code=code,
        use_device_key=False,
        now="2026-10-20T02:00:00Z",
    )
    assert recovered["ok"] is True, recovered
    assert [row["slot"] for row in recovered["slots"]] == ["recovery"]
    assert recovered["entry"]["protection"]["slots"] == [
        {"index": 0, "slot": "recovery", "kdf_profile": "scrypt-sha256"}
    ]
    assert service.read_protected(
        asset_id, version="2.0.2", recovery_code=code
    )["ok"] is True
    missing = service.read_protected(asset_id, version="2.0.2")
    assert missing["ok"] is False
    assert missing["code"] == "KDNA_PROTECTION_KEY_MISSING"
    assert service.read_protected(
        asset_id, version="2.0.2", recovery_code=code
    )["slot_index"] == 0

    # Process restart: a new service over the same library/Keychain still reads.
    restarted = KdnaProtectionService(
        library, key_store=store, work_root=tmp_path / "work"
    )
    assert restarted.read_protected(asset_id, version=version)["ok"] is True
    assert restarted.read_protected(
        asset_id, version="2.0.2", recovery_code=code
    )["ok"] is True


@pytest.mark.skipif(not LEGACY_CLI, reason="upgrade test requires the previous pinned CLI")
def test_legacy_protected_asset_survives_native_toolchain_upgrade(tmp_path, monkeypatch):
    library, store, service = make(tmp_path)
    with monkeypatch.context() as old:
        old.setenv(kdna_native.ENV_CLI_JS, LEGACY_CLI)
        created = service.create_personal(draft("2.0"), language="zh", recovery=True, now=NOW)
        assert created["ok"] is True

    assert kdna_native.resolve_cli()["cli_version"] == kdna_native.CLI_VERSION
    asset_id, version = created["asset_id"], created["version"]
    path = library.root / created["entry"]["file"]
    original = path.read_bytes()
    restarted = KdnaProtectionService(
        KdnaLibrary(library.root), key_store=store, work_root=tmp_path / "new-work"
    )
    assert restarted.read_protected(asset_id, version=version)["ok"] is True
    assert restarted.read_protected(
        asset_id, version=version, recovery_code=created["recovery_code"]
    )["ok"] is True

    revision = restarted.revise_personal(
        draft("2.0.1"), asset_id=asset_id, base_version=version, language="zh",
        recovery_code=created["recovery_code"], now=REV_NOW,
    )
    assert revision["ok"] is True
    assert restarted.read_protected(asset_id, version="2.0.1")["ok"] is True
    assert path.read_bytes() == original


def test_existing_version_and_key_account_are_never_overwritten(tmp_path):
    library, store, service = make(tmp_path)
    asset_id = f"asset:work:{uuid.uuid4()}"
    first = service.create_personal(
        draft("1.0"), language="zh", asset_id=asset_id, now=NOW
    )
    assert first["ok"] is True, first
    first_key = key_for(store, asset_id, first["version"])

    again = service.create_personal(
        draft("1.0"), language="zh", asset_id=asset_id, now=NOW
    )
    assert again["ok"] is False
    assert again["code"] == "KDNA_PROTECTION_VERSION_EXISTS"
    assert key_for(store, asset_id, first["version"]) == first_key
    assert service.read_protected(asset_id, version=first["version"])["ok"] is True
    assert list((tmp_path / "work").iterdir()) == []

    orphan_id = f"asset:work:{uuid.uuid4()}"
    store.set(SERVICE, f"{orphan_id}@2.0.0:slot0", "pre-existing-device-key")
    orphan = service.create_personal(
        draft("2.0"), language="zh", asset_id=orphan_id, now=NOW
    )
    assert orphan["ok"] is False
    assert orphan["code"] == "KDNA_PROTECTION_KEY_ACCOUNT_EXISTS"
    assert store.get(SERVICE, f"{orphan_id}@2.0.0:slot0") == "pre-existing-device-key"
    assert library.entry(orphan_id, "2.0.0")["ok"] is False
    assert list((tmp_path / "work").iterdir()) == []


def test_argon2id_profile_reads_and_revises(tmp_path):
    library, store, service = make(tmp_path)
    created = service.create_personal(
        draft("1.0"),
        language="zh",
        recovery=True,
        kdf_profile="argon2id",
        now=NOW,
    )
    assert created["ok"] is True, created
    assert {row["kdf_profile"] for row in created["slots"]} == {"argon2id"}
    asset_id, version = created["asset_id"], created["version"]
    code = created["recovery_code"]
    assert service.read_protected(asset_id, version=version)["ok"] is True
    assert service.read_protected(
        asset_id, version=version, recovery_code=code
    )["ok"] is True
    revised = service.revise_personal(
        draft("1.0.1"),
        asset_id=asset_id,
        base_version=version,
        language="zh",
        recovery_code=code,
        now=REV_NOW,
    )
    assert revised["ok"] is True, revised
    assert {row["kdf_profile"] for row in revised["slots"]} == {"argon2id"}
    assert service.read_protected(asset_id, version="1.0.1")["ok"] is True


def test_keychain_failure_install_failure_and_cleanup_failure_roll_back(
    tmp_path, monkeypatch
):
    library, store, service = make(tmp_path)

    store.fail_set = True
    failed = service.create_personal(draft("1.0"), language="zh", now=NOW)
    assert failed["ok"] is False
    assert failed["code"] == "KDNA_PROTECTION_KEYCHAIN_FAILED"
    assert store.values == {}
    assert library.assets(include_hidden=True) == []
    assert list((tmp_path / "work").iterdir()) == []

    store.fail_set = False
    real_install = library.install_protected
    monkeypatch.setattr(
        library, "install_protected", lambda *a, **k: {"ok": False, "error": "synthetic install failure"}
    )
    failed = service.create_personal(draft("1.1"), language="zh", now=NOW)
    assert failed["ok"] is False
    assert failed["code"] == "KDNA_PROTECTION_INSTALL_FAILED"
    assert store.values == {}
    assert list((tmp_path / "work").iterdir()) == []
    monkeypatch.setattr(library, "install_protected", real_install)

    real_cleanup = service._cleanup
    monkeypatch.setattr(service, "_cleanup", lambda workdir: ["synthetic"])
    failed = service.create_personal(draft("1.2"), language="zh", now=NOW)
    assert failed["ok"] is False
    assert failed["code"] == "KDNA_PROTECTION_TEMP_CLEANUP_FAILED"
    assert failed["residue"] is True
    assert library.assets(include_hidden=True) == []
    assert store.values == {}
    monkeypatch.setattr(service, "_cleanup", real_cleanup)


def test_revision_install_failure_rolls_back_new_key_and_index(tmp_path, monkeypatch):
    library, store, service = make(tmp_path)
    created = service.create_personal(
        draft("1.0"), language="zh", recovery=True, now=NOW
    )
    asset_id, version = created["asset_id"], created["version"]
    code = created["recovery_code"]
    path = library.root / created["entry"]["file"]
    before = path.read_bytes()

    real_install = library.install_protected
    monkeypatch.setattr(
        library, "install_protected",
        lambda *a, **k: {"ok": False, "error": "synthetic revision install failure"},
    )
    failed = service.revise_personal(
        draft("1.0.1"),
        asset_id=asset_id,
        base_version=version,
        language="zh",
        recovery_code=code,
        now=REV_NOW,
    )
    assert failed["ok"] is False
    assert failed["code"] == "KDNA_PROTECTION_INSTALL_FAILED"
    assert [
        row["version"] for row in library.assets(include_hidden=True)
        if row["asset_id"] == asset_id
    ] == [version]
    assert store.get(SERVICE, f"{asset_id}@1.0.1:slot0") is None
    assert path.read_bytes() == before
    assert list((tmp_path / "work").iterdir()) == []
    monkeypatch.setattr(library, "install_protected", real_install)


def test_plaintext_deletion_failure_reports_and_rolls_back(tmp_path, monkeypatch):
    library, store, service = make(tmp_path)
    real_unlink = kdna_protection._unlink_quiet

    def refuse_plaintext(path):
        if path.suffix == ".kdna" or path.name == "authored.json":
            return False
        return real_unlink(path)

    monkeypatch.setattr(kdna_protection, "_unlink_quiet", refuse_plaintext)
    # The recursive cleanup also fails, so the report is a real residue report.
    monkeypatch.setattr(kdna_protection, "_remove_tree", lambda path: ["blocked"])
    failed = service.create_personal(draft("1.0"), language="zh", now=NOW)
    assert failed["ok"] is False
    assert failed["code"] == "KDNA_PROTECTION_TEMP_CLEANUP_FAILED"
    assert failed["residue"] is True
    assert failed["rollback_incomplete"] is True
    assert library.assets(include_hidden=True) == []
    assert store.values == {}


def test_rollback_reports_incomplete_keychain_delete(tmp_path, monkeypatch):
    library, store, service = make(tmp_path)
    store.fail_delete = True
    monkeypatch.setattr(
        service,
        "_run_host",
        lambda request: {"ok": False, "code": "KDNA_PROTECTION_CREATE_FAILED", "stage": "create"},
    )
    failed = service.create_personal(draft("1.0"), language="zh", now=NOW)
    assert failed["ok"] is False
    assert failed["rollback_incomplete"] is True
    assert library.assets(include_hidden=True) == []


def test_stale_cleanup_and_unsafe_root_fail_closed(tmp_path, monkeypatch):
    work = tmp_path / "work"
    work.mkdir(mode=0o700)
    stale = work / "stale-plaintext.txt"
    stale.write_text("SENSITIVE-STALE-7f1", encoding="utf-8")
    library = KdnaLibrary(tmp_path / "library")
    store = FakeKeyStore()
    service = KdnaProtectionService(library, key_store=store, work_root=work)
    assert service._ready() is None
    assert list(work.iterdir()) == []

    stale_dir = work / "stale-dir"
    stale_dir.mkdir()
    (stale_dir / "plaintext").write_text("again", encoding="utf-8")
    monkeypatch.setattr(kdna_protection, "_remove_tree", lambda path: ["blocked"])
    unsafe = KdnaProtectionService(library, key_store=store, work_root=work)
    assert unsafe._ready()["code"] == "KDNA_PROTECTION_TEMP_ROOT_UNSAFE"
    result = unsafe.create_personal(draft("1.0"), language="zh", now=NOW)
    assert result["ok"] is False
    assert result["code"] == "KDNA_PROTECTION_TEMP_ROOT_UNSAFE"


def test_toolchain_missing_fails_closed_without_leaking_paths(tmp_path, monkeypatch):
    library, store, service = make(tmp_path)

    def unavailable():
        raise kdna_native.KdnaNativeError(
            "KDNA_CLI_VERSION_MISMATCH",
            "core package is not installed",
            {"path": "/private/tmp/kdna-f4-audit-secret"},
        )

    monkeypatch.setattr(kdna_protection._native, "resolve_cli", unavailable)
    result = service.create_personal(draft("1.0"), language="zh", now=NOW)
    assert result["ok"] is False
    assert result["code"] == "KDNA_PROTECTION_TOOLCHAIN_UNAVAILABLE"
    assert result["cause"] == "KDNA_CLI_VERSION_MISMATCH"
    assert "/private/tmp/kdna-f4-audit" not in json.dumps(result)
    assert library.assets(include_hidden=True) == []
    assert store.values == {}
    assert list((tmp_path / "work").iterdir()) == []


def test_missing_host_file_fails_closed(tmp_path, monkeypatch):
    library, store, service = make(tmp_path)
    fake = tmp_path / "package" / "kdna_protection.py"
    fake.parent.mkdir()
    monkeypatch.setattr(kdna_protection, "__file__", str(fake))
    result = service.create_personal(draft("1.0"), language="zh", now=NOW)
    assert result["ok"] is False
    assert result["code"] == "KDNA_PROTECTION_TOOLCHAIN_UNAVAILABLE"
    assert library.assets(include_hidden=True) == []
    assert store.values == {}
    assert list((tmp_path / "work").iterdir()) == []


def test_host_secrets_use_stdin_not_argv_or_environment(tmp_path, monkeypatch):
    library, store, service = make(tmp_path)
    real_run = subprocess.run
    captured: list[tuple[list[str], str, dict[str, str]]] = []

    def run_wrapper(command, **kwargs):
        captured.append((
            list(command),
            kwargs.get("input") or "",
            dict(kwargs.get("env") or {}),
        ))
        return real_run(command, **kwargs)

    monkeypatch.setattr(kdna_protection.subprocess, "run", run_wrapper)
    created = service.create_personal(
        draft("1.0"), language="zh", recovery=True, now=NOW
    )
    assert created["ok"] is True, created
    code = created["recovery_code"]
    device = key_for(store, created["asset_id"], created["version"])
    assert service.read_protected(
        created["asset_id"], version=created["version"], recovery_code=code
    )["ok"] is True
    assert captured
    host_calls = [
        (command, stdin_text)
        for command, stdin_text, _ in captured
        if Path(command[1]).name == "kdna_protection_host.js"
    ]
    assert host_calls
    for command, stdin_text, env in captured:
        assert Path(command[0]).name.startswith("node")
        assert "/private/tmp/kdna-f4-audit" not in " ".join(command)
        if code:
            assert code not in " ".join(command)
        for value in env.values():
            if code:
                assert code not in value
            assert device not in value
    assert any(code in stdin_text for _, stdin_text in host_calls)
    assert any(device in stdin_text for _, stdin_text in host_calls)

    binding = kdna_native.resolve_cli()
    version = subprocess.run(
        [binding["node"], "--version"], capture_output=True, text=True, check=True
    ).stdout.strip()
    assert int(version.lstrip("v").split(".", 1)[0]) >= 22


def test_hide_restore_uninstall_clean_and_reindex(tmp_path):
    library, store, service = make(tmp_path)
    created = service.create_personal(draft("1.0"), language="zh", now=NOW)
    asset_id, version = created["asset_id"], created["version"]
    path = library.root / created["entry"]["file"]

    assert library.assets() == []
    shown = library.set_visibility(asset_id, "visible", version)
    assert shown["ok"] is True
    assert library.assets()[0]["visibility"] == "visible"
    hidden = library.set_visibility(asset_id, "hidden", version)
    assert hidden["ok"] is True
    assert library.assets() == []
    assert library.entry(asset_id, version)["entry"]["visibility"] == "hidden"

    refused = library.uninstall(asset_id, version)
    assert refused["ok"] is False
    assert refused["code"] == "KDNA_PROTECTION_UNINSTALL_REFUSED"
    assert path.is_file()
    cleaned = library.clean(asset_id, version=version)
    assert cleaned["ok"] is False
    assert cleaned["code"] == "KDNA_PROTECTION_CLEAN_REFUSED"
    assert path.is_file()

    rebuilt = library.reindex()
    assert rebuilt["ok"] is True
    entry = library.entry(asset_id, version)["entry"]
    assert entry["protected"] is True
    assert entry["visibility"] == "hidden"
    assert entry["protection"]["has_recovery"] is False
    assert library.assets() == []


def test_protected_task_selection_is_rejected_at_creation_and_execution(tmp_path):
    library, store, service = make(tmp_path)
    created = service.create_personal(draft("1.0"), language="zh", now=NOW)
    asset_id, version = created["asset_id"], created["version"]
    spec = {"asset_id": asset_id, "asset_version": version, "judgment_ids": ["a"]}
    with pytest.raises(KdnaTaskBindingError) as creation:
        build_selected_binding(spec, library)
    assert creation.value.code == "KDNA_TASK_SELECTION_PROTECTED_UNSUPPORTED"

    binding = {
        "schema": 1,
        "mode": "selected",
        "explicit": True,
        "created_at": NOW,
        "selection": dict(spec),
        "asset": {
            "asset_id": asset_id,
            "version": version,
            "title": kdna_protection.NEUTRAL_TITLE,
            "state": "enabled",
            "asset_sha256": "sha256:" + "0" * 64,
        },
        "read": {
            "channel": "protected",
            "kind": "protected_read",
            "status": "ready",
            "tuple": None,
            "snapshot_id": "protected-snapshot:test",
            "receipt": None,
            "budget": None,
            "diagnostics": [],
            "body_bytes": 1,
            "asset_sha256": "sha256:" + "0" * 64,
        },
        "hashes": {
            "content_sha256": "sha256:" + "0" * 64,
            "prepared_block_sha256": "sha256:" + "0" * 64,
            "bytes": 1,
        },
        "attempts": [],
    }
    with pytest.raises(KdnaTaskBindingError) as execution:
        verify_selected(binding, library)
    assert execution.value.code == "KDNA_TASK_BINDING_PROTECTED_UNSUPPORTED"


def test_task_creation_returns_the_protected_selection_code(tmp_path, monkeypatch):
    from coworker.server.manager import SessionManager

    library, store, service = make(tmp_path)
    created = service.create_personal(draft("1.0"), language="zh", now=NOW)
    asset_id, version = created["asset_id"], created["version"]
    state = tmp_path / "state"
    state.mkdir(parents=True, exist_ok=True)
    (state / "prefs.json").write_text(
        json.dumps({"scratch_base": str(tmp_path / "sessions"),
                    "onboarding": {"completed": True}}),
        encoding="utf-8",
    )
    (tmp_path / "ws").mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("COWORKER_STATE_DIR", str(state))
    monkeypatch.setenv("COWORKER_LIBRARY_DIR", str(library.root))
    manager = SessionManager(workspace=tmp_path / "ws", data_dir=state)
    result = asyncio.run(manager.create_desktop_task(
        "使用个人判断",
        {
            "asset_id": asset_id,
            "asset_version": version,
            "judgment_ids": ["a"],
        },
    ))
    assert result["ok"] is False
    assert result["code"] == "KDNA_TASK_SELECTION_PROTECTED_UNSUPPORTED"
    assert manager.tasks.list() == []


def test_library_routes_dispatch_include_hidden_and_refuse_delete(
    tmp_path, monkeypatch
):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from coworker.server import library_routes

    monkeypatch.setenv("COWORKER_LIBRARY_DIR", str(tmp_path / "library"))
    monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path / "state"))
    store = FakeKeyStore()
    monkeypatch.setattr(kdna_protection, "_default_key_store", lambda: store)

    app = FastAPI()
    library_routes.register_library_routes(app, None)
    client = TestClient(app)

    created = client.post(
        "/v1/library/protected-create",
        json={
            "draft": draft("1.0"),
            "language": "zh",
            "recovery": True,
            "visibility": "hidden",
        },
    ).json()
    assert created["ok"] is True, created
    asset_id, version = created["asset_id"], created["version"]
    code = created["recovery_code"]
    assert code

    listed = client.get("/v1/library/assets").json()
    assert listed["ok"] is True and listed["assets"] == []
    hidden = client.get("/v1/library/assets?include_hidden=true").json()
    assert [row["asset_id"] for row in hidden["assets"]] == [asset_id]
    body = json.dumps(hidden, ensure_ascii=False)
    assert code not in body
    assert_no_sentinels(body)

    read = client.post(
        "/v1/library/native-read",
        json={"asset_id": asset_id, "version": version, "mode": "catalog"},
    ).json()
    assert read["ok"] is True and read["protected"] is True

    with_code = client.post(
        "/v1/library/protected-read",
        json={
            "asset_id": asset_id,
            "version": version,
            "mode": "catalog",
            "recovery_code": code,
        },
    ).json()
    assert with_code["ok"] is True and with_code["slot_index"] == 1

    revised = client.post(
        "/v1/library/author-revise",
        json={
            "draft": draft("1.0.1"),
            "asset_id": asset_id,
            "base_version": version,
            "language": "zh",
            "recovery_code": code,
            "note": SENSITIVE[7],
        },
    ).json()
    assert revised["ok"] is True, revised
    assert client.post(
        "/v1/library/uninstall", json={"asset_id": asset_id, "version": version}
    ).json()["code"] == "KDNA_PROTECTION_UNINSTALL_REFUSED"
    assert client.post(
        "/v1/library/clean", json={"asset_id": asset_id, "version": version}
    ).json()["code"] == "KDNA_PROTECTION_CLEAN_REFUSED"

    visible = client.post(
        "/v1/library/visibility",
        json={"asset_id": asset_id, "version": version, "visibility": "visible"},
    ).json()
    assert visible["ok"] is True
    assert client.get("/v1/library/assets").json()["assets"][0]["asset_id"] == asset_id
    assert client.post(
        "/v1/library/visibility",
        json={"asset_id": asset_id, "version": version, "visibility": "hidden"},
    ).json()["ok"] is True
    assert client.get("/v1/library/assets").json()["assets"] == []
