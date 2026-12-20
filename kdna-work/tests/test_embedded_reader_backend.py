"""Wave C1 — embedded KDNA Reader backend & packaging contract tests.

Covers:
1. ``GET /v1/library/assets/{asset_id}/{version}/raw-bytes``:
   - 200 raw container bytes for installed unprotected assets with
     ``application/vnd.kdna.asset`` and ``Cache-Control: private, no-store``;
   - 403 ``protected_asset_raw_bytes_forbidden`` fail-closed for protected
     assets (both index-flagged and live-manifest defense-in-depth);
   - 403 symlink refusal and library-root path-escape refusal;
   - 409 digest mismatch and 404 unknown coordinate.
2. ``POST /v1/library/protected-read`` with ``whole_asset`` and ``expand``:
   - ``whole_asset`` returns isomorphic standard ``envelope`` + ``whole_asset``
     content + minted ``expansion_handles``;
   - ``expand`` passes through ``kdna_protection_host.js`` and expands deferred
     targets cleanly via the official protected-read contract;
   - fail-closed rejection on missing/malformed/stale/expired/untrusted handles.
3. ``POST /v1/library/protected-import`` for external single-slot ``password``
   encrypted ``.kdna`` containers:
   - wrong password rejected with HTTP 403 and zero state/Keychain/temp residue;
   - empty password rejected with HTTP 400;
   - valid password re-wraps in memory to Work's standard two-slot personal
     vault (Keychain device key + one-time recovery code), immediately readable
     with Keychain device key and new recovery code, rejecting the old password;
   - full scan of library, state dir, temp root, and Python logs confirms zero
     plaintext and zero credential residue.
4. macOS ``tauri.conf.json`` & ``check_macos_kdna_associations.py`` contract
   for ``com.aikdna.kdna.asset`` ``Editor`` / ``Alternate`` (so KDNA Reader
   retains Finder double-click ownership without duplicate UTI exports).
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import plistlib
import runpy
import stat
import time
from pathlib import Path
from typing import Any
from urllib.parse import quote

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import coworker.tools.kdna_protection as kdna_protection
from coworker.server import library_routes
from coworker.tools import kdna_native
from coworker.tools.kdna_authoring import authoring_from_draft, create_from_draft
from coworker.tools.kdna_library import KdnaLibrary, _native_manifest, _sha256
from coworker.tools.kdna_protection import (
    NEUTRAL_HISTORY,
    NEUTRAL_SUMMARY,
    NEUTRAL_TITLE,
    SERVICE,
    InMemoryKeyStore,
    KdnaProtectionService,
)

REPO = Path(__file__).resolve().parents[1]
REAL_CLI = os.environ.get(kdna_native.ENV_CLI_JS)
requires_cli = pytest.mark.skipif(
    not REAL_CLI, reason="embedded reader backend tests require COWORKER_KDNA_CLI_JS"
)

NOW = "2026-11-30T00:00:00Z"

SENTINELS = (
    "EXT-SINGLE-SLOT-TITLE-9z3",
    "EXT-SINGLE-SLOT-SUMMARY-9z3",
    "EXT-SINGLE-SLOT-KEYWORD-9z3",
    "EXT-SINGLE-SLOT-QUESTION-9z3",
    "EXT-SINGLE-SLOT-JUDGMENT-9z3",
    "EXT-SINGLE-SLOT-WHY-9z3",
    "EXT-SINGLE-SLOT-SOURCE-9z3",
    "EXT-SINGLE-SLOT-COND-9z3",
)


def _draft(*, sensitive: bool = False, multi_issue: bool = False, version: str = "1.0") -> dict[str, Any]:
    if sensitive:
        issues = [{
            "id": "issue-primary",
            "question": SENTINELS[3],
            "judgment": SENTINELS[4],
            "why": SENTINELS[5],
            "conditions": SENTINELS[7],
            "source": SENTINELS[6],
        }]
        return {
            "id": "ext-single-slot",
            "title": SENTINELS[0],
            "summary": SENTINELS[1],
            "domain": "work",
            "relation": "mine",
            "version": version,
            "issues": issues,
        }
    issues = [{
        "id": "issue-one",
        "question": "When should a public document require peer sign-off?",
        "judgment": "Require one independent review before external publication.",
        "why": "Independent review catches unverified claims and scope omissions.",
        "conditions": "Applies to external releases.",
        "source": "internal publication policy",
    }]
    if multi_issue:
        issues.append({
            "id": "issue-two",
            "question": "When may an urgent fix skip staged rollout?",
            "judgment": "Only when active user data loss is confirmed and rollback is ready.",
            "why": "Unstaged rollouts expand blast radius unless damage is already active.",
            "conditions": "Requires incident commander confirmation.",
            "source": "incident response handbook",
        })
    return {
        "id": "embedded-reader-test",
        "title": "Embedded Reader Test Asset",
        "summary": "Public test asset for embedded reader backend verification.",
        "domain": "work",
        "relation": "mine",
        "version": version,
        "issues": issues,
    }


def _make_app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[TestClient, InMemoryKeyStore, Path, Path]:
    lib_dir = tmp_path / "library"
    state_dir = tmp_path / "state"
    monkeypatch.setenv("COWORKER_LIBRARY_DIR", str(lib_dir))
    monkeypatch.setenv("COWORKER_STATE_DIR", str(state_dir))
    store = InMemoryKeyStore()
    monkeypatch.setattr(kdna_protection, "_default_key_store", lambda: store)
    app = FastAPI()
    library_routes.register_library_routes(app, None)
    client = TestClient(app, raise_server_exceptions=False)
    return client, store, lib_dir, state_dir


def _build_external_single_slot_password_kdna(
    tmp_path: Path,
    *,
    external_password: str,
    kdf_profile: str = "scrypt-sha256",
) -> tuple[Path, dict[str, Any]]:
    """Create a real single-slot `password`-encrypted `.kdna` outside the library."""
    authored = authoring_from_draft(_draft(sensitive=True, version="1.0"), language="zh", now=NOW)
    authored["authored"]["manifest"]["keywords"] = [SENTINELS[2]]
    authored_json = tmp_path / "ext-authored.json"
    authored_json.write_text(
        json.dumps(authored["authored"], ensure_ascii=False), encoding="utf-8"
    )
    normal = tmp_path / "ext-normal.kdna"
    created = kdna_native.create(str(authored_json), str(normal))
    assert created["ok"] is True, created
    manifest = _native_manifest(normal)
    assert manifest["title"] == SENTINELS[0]

    helper_service = KdnaProtectionService(
        KdnaLibrary(tmp_path / "builder-lib"),
        key_store=InMemoryKeyStore(),
        work_root=tmp_path / "builder-work",
    )
    protected = tmp_path / "colleague-shared.kdna"
    wrapped = helper_service._run_host({
        "op": "create",
        "input": str(normal),
        "output": str(protected),
        "asset_uid": manifest["asset_uid"],
        "slots": [
            {"slot": "password", "kdf_profile": kdf_profile, "password": external_password},
        ],
    })
    assert wrapped["ok"] is True, wrapped
    # Remove intermediate build artifacts so only the external encrypted file stays.
    authored_json.unlink()
    normal.unlink()
    return protected, manifest


def _scan_tree_for_leaks(root: Path, secrets_to_forbid: tuple[str, ...]) -> list[str]:
    """Return every `(path, token)` pair found in any regular file under `root`."""
    hits: list[str] = []
    if not root.exists():
        return hits
    for path in sorted(root.rglob("*")):
        if not path.is_file() or path.is_symlink():
            continue
        raw_text = path.read_bytes().decode("latin-1")
        try:
            utf8_text = path.read_bytes().decode("utf-8", errors="ignore")
        except Exception:
            utf8_text = ""
        for token in secrets_to_forbid:
            if token and (token in raw_text or token in utf8_text):
                hits.append(f"{path}:{token}")
    return hits


# --------------------------------------------------------------------------- #
# 1. GET /v1/library/assets/{asset_id}/{version}/raw-bytes
# --------------------------------------------------------------------------- #


@requires_cli
def test_raw_bytes_serves_unprotected_and_forbids_protected_and_symlinks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    client, _store, lib_dir, _state_dir = _make_app(tmp_path, monkeypatch)

    # Install one public (unprotected) asset.
    lib = KdnaLibrary(lib_dir)
    pub = create_from_draft(_draft(sensitive=False, multi_issue=True), language="en", library=lib)
    assert pub["ok"] is True, pub
    pub_entry = pub["entry"]
    pub_id = pub_entry["asset_id"]
    pub_ver = pub_entry["version"]
    pub_path = lib_dir / pub_entry["file"]
    expected_bytes = pub_path.read_bytes()
    expected_sha = f"sha256:{hashlib.sha256(expected_bytes).hexdigest()}"

    # 1a. Public asset returns 200 with exact bytes and required headers.
    url = f"/v1/library/assets/{quote(pub_id, safe='')}/{quote(pub_ver, safe='')}/raw-bytes"
    resp = client.get(url)
    assert resp.status_code == 200, resp.text
    assert resp.content == expected_bytes
    assert resp.headers["content-type"].startswith("application/vnd.kdna.asset")
    assert resp.headers["cache-control"] == "private, no-store"
    assert resp.headers["x-content-type-options"] == "nosniff"
    assert resp.headers["x-kdna-asset-sha256"] == expected_sha

    # 1b. Protected asset ALWAYS fails closed with 403 protected_asset_raw_bytes_forbidden
    #     (both while hidden and when marked visible).
    created = client.post(
        "/v1/library/protected-create",
        json={"draft": _draft(sensitive=True), "language": "zh", "recovery": True, "visibility": "hidden"},
    ).json()
    assert created["ok"] is True, created
    prot_id = created["asset_id"]
    prot_ver = created["version"]
    prot_url = f"/v1/library/assets/{quote(prot_id, safe='')}/{quote(prot_ver, safe='')}/raw-bytes"

    denied_hidden = client.get(prot_url)
    assert denied_hidden.status_code == 403
    assert denied_hidden.json()["ok"] is False
    assert denied_hidden.json()["code"] == "protected_asset_raw_bytes_forbidden"

    client.post(
        "/v1/library/visibility",
        json={"asset_id": prot_id, "version": prot_ver, "visibility": "visible"},
    )
    denied_visible = client.get(prot_url)
    assert denied_visible.status_code == 403
    assert denied_visible.json()["code"] == "protected_asset_raw_bytes_forbidden"

    # 1c. Defense-in-depth: even if library.json is tampered to claim protected=False,
    #     live manifest inspection STILL fails closed with 403 protected_asset_raw_bytes_forbidden.
    idx_path = lib_dir / "library.json"
    idx_data = json.loads(idx_path.read_text(encoding="utf-8"))
    for row in idx_data["assets"]:
        if row["asset_id"] == prot_id and row["version"] == prot_ver:
            row["protected"] = False
            row["requires_decryption"] = False
    idx_path.write_text(json.dumps(idx_data, ensure_ascii=False, indent=2), encoding="utf-8")

    denied_tampered = client.get(prot_url)
    assert denied_tampered.status_code == 403
    assert denied_tampered.json()["code"] == "protected_asset_raw_bytes_forbidden"

    # 1d. Symlink refusal: replacing the public asset file with a symlink fails closed with 403.
    outside_secret = tmp_path / "outside-secret.kdna"
    outside_secret.write_bytes(b"SECRET-OUTSIDE-BYTES")
    pub_path.unlink()
    pub_path.symlink_to(outside_secret)
    symlink_resp = client.get(url)
    assert symlink_resp.status_code == 403
    assert symlink_resp.json()["code"] == "KDNA_LIBRARY_SYMLINK_REFUSED"
    assert b"SECRET-OUTSIDE-BYTES" not in symlink_resp.content

    # 1e. Path traversal in index fails closed with 403.
    idx_data = json.loads(idx_path.read_text(encoding="utf-8"))
    for row in idx_data["assets"]:
        if row["asset_id"] == pub_id and row["version"] == pub_ver:
            row["file"] = "../library.json"
    idx_path.write_text(json.dumps(idx_data, ensure_ascii=False, indent=2), encoding="utf-8")
    escape_resp = client.get(url)
    assert escape_resp.status_code == 403
    assert escape_resp.json()["code"] == "KDNA_LIBRARY_PATH_UNSAFE"

    # 1f. Unknown asset/version returns 404.
    missing_resp = client.get("/v1/library/assets/asset%3Awork%3Amissing/1.0.0/raw-bytes")
    assert missing_resp.status_code == 404

    # 1g. Malformed container (missing manifest or non-dict payload) fails closed with 422 (never 500).
    import zipfile

    malformed_no_manifest = lib_dir / "assets" / "malformed-empty.kdna"
    malformed_no_manifest.write_bytes(b"not-a-zip-container")
    malformed_bad_payload = lib_dir / "assets" / "malformed-payload.kdna"
    with zipfile.ZipFile(malformed_bad_payload, "w") as zf:
        zf.writestr("kdna.json", json.dumps({"asset_id": pub_id, "payload": "corrupted-non-dict"}))

    idx_data = json.loads(idx_path.read_text(encoding="utf-8"))
    for row in idx_data["assets"]:
        if row["asset_id"] == pub_id and row["version"] == pub_ver:
            row["file"] = "assets/malformed-empty.kdna"
            row["sha256"] = f"sha256:{hashlib.sha256(malformed_no_manifest.read_bytes()).hexdigest()}"
    idx_path.write_text(json.dumps(idx_data, ensure_ascii=False, indent=2), encoding="utf-8")
    empty_manifest_resp = client.get(url)
    assert empty_manifest_resp.status_code == 422
    assert empty_manifest_resp.json()["code"] == "KDNA_LIBRARY_MANIFEST_INVALID"

    for row in idx_data["assets"]:
        if row["asset_id"] == pub_id and row["version"] == pub_ver:
            row["file"] = "assets/malformed-payload.kdna"
            row["sha256"] = f"sha256:{hashlib.sha256(malformed_bad_payload.read_bytes()).hexdigest()}"
    idx_path.write_text(json.dumps(idx_data, ensure_ascii=False, indent=2), encoding="utf-8")
    bad_payload_resp = client.get(url)
    assert bad_payload_resp.status_code == 422
    assert bad_payload_resp.json()["code"] == "KDNA_LIBRARY_MANIFEST_INVALID"


# --------------------------------------------------------------------------- #
# 2. POST /v1/library/protected-read — whole_asset & expand
# --------------------------------------------------------------------------- #


@requires_cli
def test_protected_read_whole_asset_and_expand_roundtrip_and_guards(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    client, _store, _lib_dir, _state_dir = _make_app(tmp_path, monkeypatch)

    created = client.post(
        "/v1/library/protected-create",
        json={
            "draft": _draft(sensitive=False, multi_issue=True),
            "language": "en",
            "recovery": True,
            "visibility": "hidden",
        },
    ).json()
    assert created["ok"] is True, created
    asset_id = created["asset_id"]
    version = created["version"]

    # 2a. whole_asset returns standard isomorphic envelope + whole_asset + minted expansion_handles.
    whole_resp = client.post(
        "/v1/library/protected-read",
        json={"asset_id": asset_id, "version": version, "mode": "whole_asset"},
    )
    assert whole_resp.status_code == 200, whole_resp.text
    whole = whole_resp.json()
    assert whole["ok"] is True, whole
    assert whole["protected"] is True
    assert whole["status"] == "ready"
    assert whole["envelope"]["mode"] == "whole_asset"
    assert whole["envelope"]["contract"] == "kdna.protected-read/0.1.0-candidate"
    assert isinstance(whole["whole_asset"], dict)
    assert whole["whole_asset"] == whole["envelope"]["content"]
    handles = whole.get("expansion_handles") or []
    assert len(handles) >= 2, f"expected deferred expansion handles in whole_asset, got {handles}"

    # 2b. Expand a deferred judgment handle from whole_asset.
    judgment_handle = next(
        (h for h in handles if (h.get("target") or {}).get("kind") == "judgment"),
        handles[0],
    )
    expand_resp = client.post(
        "/v1/library/protected-read",
        json={
            "asset_id": asset_id,
            "version": version,
            "mode": "expand",
            "handle": judgment_handle,
        },
    )
    assert expand_resp.status_code == 200, expand_resp.text
    expanded = expand_resp.json()
    assert expanded["ok"] is True, expanded
    assert expanded["status"] == "ready"
    assert expanded["envelope"]["mode"] == "expand"
    assert isinstance(expanded["expanded"], dict)
    closure_targets = [
        (n.get("target") or {}).get("id")
        for n in (expanded["envelope"]["content"].get("closure") or [])
    ]
    assert judgment_handle["target"]["id"] in closure_targets

    # 2c. Fail-closed guards on expand inputs & handles.
    no_handle = client.post(
        "/v1/library/protected-read",
        json={"asset_id": asset_id, "version": version, "mode": "expand"},
    )
    assert no_handle.status_code == 400
    assert no_handle.json()["code"] == "KDNA_PROTECTION_HANDLE_INVALID"

    handle_on_catalog = client.post(
        "/v1/library/protected-read",
        json={"asset_id": asset_id, "version": version, "mode": "catalog", "handle": judgment_handle},
    )
    assert handle_on_catalog.status_code == 400
    assert handle_on_catalog.json()["code"] == "KDNA_PROTECTION_HANDLE_INVALID"

    wrong_sel = client.post(
        "/v1/library/protected-read",
        json={
            "asset_id": asset_id,
            "version": version,
            "mode": "expand",
            "handle": judgment_handle,
            "selection": {
                "asset_id": asset_id,
                "asset_version": version,
                "judgment_ids": [judgment_handle["target"]["id"]],
            },
        },
    )
    assert wrong_sel.status_code == 400
    assert wrong_sel.json()["code"] == "KDNA_PROTECTION_SELECTION_INVALID"

    forged_target = dict(judgment_handle, target={"kind": "judgment", "id": "nonexistent-target-id"})
    untrusted = client.post(
        "/v1/library/protected-read",
        json={"asset_id": asset_id, "version": version, "mode": "expand", "handle": forged_target},
    ).json()
    assert untrusted["ok"] is False
    assert untrusted.get("diagnostic") == "READ_HANDLE_UNTRUSTED"

    stale_handle = dict(judgment_handle, A="sha256:" + "0" * 64)
    stale = client.post(
        "/v1/library/protected-read",
        json={"asset_id": asset_id, "version": version, "mode": "expand", "handle": stale_handle},
    ).json()
    assert stale["ok"] is False
    assert stale.get("diagnostic") == "READ_HANDLE_STALE"

    expired_handle = dict(judgment_handle, expires_at=int(time.time() * 1000) - 60_000)
    expired = client.post(
        "/v1/library/protected-read",
        json={"asset_id": asset_id, "version": version, "mode": "expand", "handle": expired_handle},
    ).json()
    assert expired["ok"] is False
    assert expired.get("diagnostic") == "READ_HANDLE_EXPIRED"

    # Stripping any required handle coordinate (asset_id / asset_version / A / C) must fail closed.
    for required_field in ("asset_id", "asset_version", "A", "C"):
        trimmed_handle = {k: v for k, v in judgment_handle.items() if k != required_field}
        trimmed_resp = client.post(
            "/v1/library/protected-read",
            json={"asset_id": asset_id, "version": version, "mode": "expand", "handle": trimmed_handle},
        )
        assert trimmed_resp.status_code == 400, (required_field, trimmed_resp.text)
        assert trimmed_resp.json()["code"] == "KDNA_PROTECTION_HANDLE_INVALID"


# --------------------------------------------------------------------------- #
# 3. POST /v1/library/protected-import — single-slot password -> two-slot vault
# --------------------------------------------------------------------------- #


@requires_cli
def test_protected_import_rewraps_single_slot_password_into_two_slot_vault_with_zero_leak(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
):
    caplog.set_level(logging.DEBUG)
    client, store, lib_dir, state_dir = _make_app(tmp_path, monkeypatch)

    external_password = "SharedColleaguePassphrase!#2026-Secret-77"
    external_file, _ext_manifest = _build_external_single_slot_password_kdna(
        tmp_path, external_password=external_password
    )
    original_external_bytes = external_file.read_bytes()

    # Passwordless inspect confirms single-slot password container.
    inspected = client.post("/v1/library/protected-inspect", json={"path": str(external_file)})
    assert inspected.status_code == 200, inspected.text
    inspect_body = inspected.json()
    assert inspect_body["ok"] is True
    assert inspect_body["slots"] == [{"index": 0, "slot": "password", "kdf_profile": "scrypt-sha256"}]
    assert inspect_body["has_recovery"] is False

    # 3a. Empty password -> HTTP 400, zero side effects.
    empty_resp = client.post(
        "/v1/library/protected-import",
        json={"path": str(external_file), "password": ""},
    )
    assert empty_resp.status_code == 400
    assert empty_resp.json()["code"] == "KDNA_PROTECTION_CREDENTIAL_INVALID"
    assert store.values == {}
    assert client.get("/v1/library/assets?include_hidden=true").json()["assets"] == []

    # 3b. Wrong password -> HTTP 403 fail-closed, zero state/Keychain/temp residue.
    wrong_resp = client.post(
        "/v1/library/protected-import",
        json={"path": str(external_file), "password": "totally-wrong-password"},
    )
    assert wrong_resp.status_code == 403, (wrong_resp.status_code, wrong_resp.text)
    assert wrong_resp.json()["ok"] is False
    assert wrong_resp.json()["code"] == "KDNA_PROTECTION_AUTHENTICATION_FAILED"
    assert store.values == {}
    assert client.get("/v1/library/assets?include_hidden=true").json()["assets"] == []
    assert external_file.read_bytes() == original_external_bytes
    work_root = state_dir / "kdna-protection-tmp"
    assert not work_root.exists() or list(work_root.iterdir()) == []

    # 3c. Correct password -> re-wraps in memory into Work two-slot personal vault [device, recovery].
    imp_resp = client.post(
        "/v1/library/protected-import",
        json={
            "path": str(external_file),
            "password": external_password,
            "visibility": "hidden",
            "label": "个人金库导入规则",
        },
    )
    assert imp_resp.status_code == 200, imp_resp.text
    imported = imp_resp.json()
    assert imported["ok"] is True, imported
    assert imported["imported"] is True
    assert imported["rewrapped"] is True
    assert imported["protected"] is True
    assert imported["has_recovery"] is True
    assert imported["needs_device_binding"] is False
    assert imported["slots"] == [
        {"index": 0, "slot": "device", "kdf_profile": "scrypt-sha256"},
        {"index": 1, "slot": "recovery", "kdf_profile": "scrypt-sha256"},
    ]
    vault_recovery = imported["recovery_code"]
    assert isinstance(vault_recovery, str) and len(vault_recovery) == 64

    asset_id = imported["asset_id"]
    version = imported["version"]
    device_key = store.get(SERVICE, f"{asset_id}@{version}:slot0")
    assert device_key and device_key != external_password

    # Original external file was NEVER modified in place.
    assert external_file.read_bytes() == original_external_bytes

    # Vault file on disk has 0600 permissions, neutral manifest, and re-wrapped ciphertext.
    vault_file = lib_dir / imported["entry"]["file"]
    assert vault_file.is_file()
    assert stat.S_IMODE(vault_file.stat().st_mode) == 0o600
    assert vault_file.read_bytes() != original_external_bytes
    vault_manifest = _native_manifest(vault_file)
    assert vault_manifest["title"] == NEUTRAL_TITLE
    assert vault_manifest["summary"] == NEUTRAL_SUMMARY
    assert vault_manifest["history"]["statement"] == NEUTRAL_HISTORY
    assert vault_manifest["history"]["entries"] == []
    assert "creator" not in vault_manifest
    assert "keywords" not in vault_manifest

    # Immediately readable via Keychain device key (no password supplied).
    read_device = client.post(
        "/v1/library/protected-read",
        json={"asset_id": asset_id, "version": version, "mode": "whole_asset"},
    ).json()
    assert read_device["ok"] is True, read_device
    assert read_device["slot_index"] == 0
    catalog_rows = read_device.get("catalog") or []
    assert catalog_rows and catalog_rows[0]["focus"] == SENTINELS[3]

    # Immediately readable via the new vault recovery code.
    read_recovery = client.post(
        "/v1/library/protected-read",
        json={
            "asset_id": asset_id,
            "version": version,
            "mode": "catalog",
            "recovery_code": vault_recovery,
        },
    ).json()
    assert read_recovery["ok"] is True, read_recovery
    assert read_recovery["slot_index"] == 1

    # Old single-slot password no longer unlocks the vault asset.
    read_old_pw = client.post(
        "/v1/library/protected-read",
        json={
            "asset_id": asset_id,
            "version": version,
            "mode": "catalog",
            "password": external_password,
            "slot_index": 0,
        },
    ).json()
    assert read_old_pw["ok"] is False
    assert read_old_pw["code"] == "KDNA_PROTECTION_AUTHENTICATION_FAILED"

    # raw-bytes endpoint refuses the newly re-wrapped vault asset with 403.
    raw_refused = client.get(
        f"/v1/library/assets/{quote(asset_id, safe='')}/{quote(version, safe='')}/raw-bytes"
    )
    assert raw_refused.status_code == 403
    assert raw_refused.json()["code"] == "protected_asset_raw_bytes_forbidden"

    # Duplicate import refuses to overwrite existing vault version.
    dup_resp = client.post(
        "/v1/library/protected-import",
        json={"path": str(external_file), "password": external_password},
    ).json()
    assert dup_resp["ok"] is False
    assert dup_resp["code"] == "KDNA_PROTECTION_VERSION_EXISTS"

    # ZERO PLAINTEXT & ZERO SECRET RESIDUE SCAN across library, state dir, temp root, and logs.
    assert not work_root.exists() or list(work_root.iterdir()) == []
    forbidden = (*SENTINELS, external_password, device_key, vault_recovery)
    assert _scan_tree_for_leaks(lib_dir, forbidden) == []
    assert _scan_tree_for_leaks(state_dir, forbidden) == []
    for token in forbidden:
        assert token not in caplog.text, f"secret leaked into Python logs: {token}"
    # Response itself must never echo external password or device key.
    imported_without_recovery = {k: v for k, v in imported.items() if k != "recovery_code"}
    response_json = json.dumps(imported_without_recovery, ensure_ascii=False)
    for token in forbidden:
        assert token not in response_json, f"secret leaked in import response: {token}"


# --------------------------------------------------------------------------- #
# 4. macOS .kdna Editor/Alternate file association gate
# --------------------------------------------------------------------------- #


def test_tauri_conf_and_macos_association_checker_verify_editor_alternate(tmp_path: Path):
    checker_path = REPO / "packaging" / "check_macos_kdna_associations.py"
    tauri_conf = REPO / "surfaces" / "gui" / "src-tauri" / "tauri.conf.json"
    mod = runpy.run_path(str(checker_path))
    check_tauri = mod["check_tauri_kdna_associations"]
    check_app = mod["check_macos_kdna_associations"]

    # Source tauri.conf.json must pass strict Editor/Alternate check (no exportedType).
    check_tauri(tauri_conf)

    # Built .app Info.plist with Editor/Alternate for Work + Viewer/Alternate for Reader passes.
    app = tmp_path / "kdna work.app"
    info_path = app / "Contents" / "Info.plist"
    info_path.parent.mkdir(parents=True)
    info = {
        "CFBundleDocumentTypes": [
            {
                "LSItemContentTypes": ["com.aikdna.kdna.asset"],
                "CFBundleTypeRole": "Editor",
                "LSHandlerRank": "Alternate",
                "CFBundleTypeExtensions": ["kdna"],
            },
            {
                "LSItemContentTypes": ["private.kdna.judgment-asset"],
                "CFBundleTypeRole": "Viewer",
                "LSHandlerRank": "Alternate",
            },
        ],
    }
    info_path.write_bytes(plistlib.dumps(info))
    check_app(app)

    # Reintroducing Owner rank or duplicate UTExportedTypeDeclarations fails closed.
    info["CFBundleDocumentTypes"][0]["LSHandlerRank"] = "Owner"
    info_path.write_bytes(plistlib.dumps(info))
    with pytest.raises(SystemExit, match="expected one Alternate Editor/Viewer"):
        check_app(app)

    info["CFBundleDocumentTypes"][0]["LSHandlerRank"] = "Alternate"
    info["UTExportedTypeDeclarations"] = [
        {
            "UTTypeIdentifier": "com.aikdna.kdna.asset",
            "UTTypeConformsTo": ["public.data"],
        }
    ]
    info_path.write_bytes(plistlib.dumps(info))
    with pytest.raises(SystemExit, match="must not export UTIs owned by KDNA Reader"):
        check_app(app)

    info.pop("UTExportedTypeDeclarations")
    # Invalid role on Work UTI fails closed.
    info["CFBundleDocumentTypes"][0]["CFBundleTypeRole"] = "None"
    info_path.write_bytes(plistlib.dumps(info))
    with pytest.raises(SystemExit, match="expected one Alternate Editor/Viewer"):
        check_app(app)


@requires_cli
def test_raw_bytes_digest_mismatch_returns_409_and_native_read_forwards_expand(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    client, _store, lib_dir, _state_dir = _make_app(tmp_path, monkeypatch)

    # Unprotected asset modified after install -> 409 KDNA_LIBRARY_FILE_CHANGED.
    lib = KdnaLibrary(lib_dir)
    pub = create_from_draft(_draft(sensitive=False), language="en", library=lib)
    assert pub["ok"] is True
    pub_entry = pub["entry"]
    pub_path = lib_dir / pub_entry["file"]
    pub_path.write_bytes(pub_path.read_bytes() + b"\x00tamper")
    url = f"/v1/library/assets/{quote(pub_entry['asset_id'], safe='')}/{quote(pub_entry['version'], safe='')}/raw-bytes"
    tampered = client.get(url)
    assert tampered.status_code == 409
    assert tampered.json()["code"] == "KDNA_LIBRARY_FILE_CHANGED"

    # Protected asset expand also works when invoked via /v1/library/native-read.
    created = client.post(
        "/v1/library/protected-create",
        json={"draft": _draft(sensitive=False, multi_issue=True), "language": "en", "recovery": True},
    ).json()
    assert created["ok"] is True
    whole = client.post(
        "/v1/library/native-read",
        json={"asset_id": created["asset_id"], "version": created["version"], "mode": "whole_asset"},
    ).json()
    assert whole["ok"] is True and whole.get("expansion_handles")
    handle = whole["expansion_handles"][0]
    expanded = client.post(
        "/v1/library/native-read",
        json={
            "asset_id": created["asset_id"],
            "version": created["version"],
            "mode": "expand",
            "handle": handle,
        },
    ).json()
    assert expanded["ok"] is True
    assert expanded["envelope"]["mode"] == "expand"


@requires_cli
def test_single_slot_password_rewrap_rollback_on_keychain_failure_and_legacy_field_compat(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    class FailingStore(InMemoryKeyStore):
        def __init__(self) -> None:
            super().__init__()
            self.fail_set = False

        def set(self, service: str, account: str, value: str) -> None:
            if self.fail_set:
                raise RuntimeError("keychain unavailable")
            super().set(service, account, value)

    lib_dir = tmp_path / "library"
    state_dir = tmp_path / "state"
    monkeypatch.setenv("COWORKER_LIBRARY_DIR", str(lib_dir))
    monkeypatch.setenv("COWORKER_STATE_DIR", str(state_dir))
    store = FailingStore()
    monkeypatch.setattr(kdna_protection, "_default_key_store", lambda: store)
    app = FastAPI()
    library_routes.register_library_routes(app, None)
    client = TestClient(app, raise_server_exceptions=False)

    ext_pw = "SingleSlotFallbackPass#99"
    external_file, _ = _build_external_single_slot_password_kdna(tmp_path, external_password=ext_pw)

    # Keychain failure during re-wrap rolls back completely with zero residue.
    store.fail_set = True
    failed = client.post(
        "/v1/library/protected-import",
        json={"path": str(external_file), "password": ext_pw},
    ).json()
    assert failed["ok"] is False
    assert failed["code"] == "KDNA_PROTECTION_KEYCHAIN_FAILED"
    assert store.values == {}
    assert client.get("/v1/library/assets?include_hidden=true").json()["assets"] == []
    work_root = state_dir / "kdna-protection-tmp"
    assert not work_root.exists() or list(work_root.iterdir()) == []

    # Legacy recovery_code field on a single-slot password .kdna also triggers clean vault re-wrap.
    store.fail_set = False
    imported = client.post(
        "/v1/library/protected-import",
        json={"path": str(external_file), "recovery_code": ext_pw, "visibility": "hidden"},
    ).json()
    assert imported["ok"] is True, imported
    assert imported["rewrapped"] is True
    assert [row["slot"] for row in imported["slots"]] == ["device", "recovery"]
    assert imported["recovery_code"]
    assert client.post(
        "/v1/library/protected-read",
        json={"asset_id": imported["asset_id"], "version": imported["version"], "mode": "catalog"},
    ).json()["ok"] is True
