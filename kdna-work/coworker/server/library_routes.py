"""B2 — judgment library REST surface.

Thin HTTP over ``coworker.tools.kdna_library.KdnaLibrary`` (see that module for
the layout rules): status / assets / install / uninstall / state / search /
recommend / reindex. Mounted via a single ``register_library_routes(app,
manager)`` call, same pattern as the KDNA and local-setup routes.

The library root defaults to ``~/kdna-library`` (override:
``$COWORKER_LIBRARY_DIR``) — deliberately user-level so it can live inside a
Drive-synced folder (the BYO sync story, Wave 10 §D2).
"""

from __future__ import annotations

import errno
import hashlib
import io
import json
import os
import stat
import tempfile
import threading
import zipfile
import zlib
from pathlib import Path
from typing import Any

from fastapi.responses import JSONResponse, Response

from ..tools import kdna_packs as _packs
from ..tools.kdna_authoring import create_from_draft
from ..tools.kdna_library import MAX_MANIFEST_BYTES, KdnaLibrary
from ..tools.kdna_protection import PROTECTED_REPRESENTATION, KdnaProtectionService
from ..tools.kdna_revision import revise_from_draft

#: Maximum raw .kdna container size served to the Browser Web Worker reader.
MAX_RAW_ASSET_BYTES = 25 * 1024 * 1024


def _read_manifest_from_bytes(raw_bytes: bytes) -> dict[str, Any]:
    """Read `kdna.json` from already-loaded container bytes (bounded against zip bombs)."""
    try:
        with zipfile.ZipFile(io.BytesIO(raw_bytes)) as container:
            info = container.getinfo("kdna.json")
            if info.file_size > MAX_MANIFEST_BYTES:
                return {}
            with container.open(info) as handle:
                raw = handle.read(MAX_MANIFEST_BYTES + 1)
            if len(raw) > MAX_MANIFEST_BYTES:
                return {}
            value = json.loads(raw)
    except (
        OSError, KeyError, ValueError, EOFError, RuntimeError,
        NotImplementedError, zipfile.BadZipFile, zlib.error,
    ):
        return {}
    return value if isinstance(value, dict) else {}


def register_library_routes(app, manager) -> None:
    """Attach the judgment-library endpoints (called once from create_app)."""

    _lib: dict[str, KdnaLibrary] = {}
    _protection_lock = threading.Lock()

    def library() -> KdnaLibrary:
        # Lazily built + cached; the root is process-wide, not per-workspace.
        lib = _lib.get("lib")
        if lib is None:
            lib = KdnaLibrary()
            _lib["lib"] = lib
        return lib

    def protection() -> KdnaProtectionService:
        # The service constructor creates/cleans its private temp root; serialize
        # first construction so two concurrent first requests cannot race it.
        with _protection_lock:
            service = _lib.get("protection")
            if service is None:
                service = KdnaProtectionService(library())
                _lib["protection"] = service
            return service

    def protected_response(result: Any) -> Any:
        """Protected input errors are HTTP 400; domain results stay JSON 200."""
        if isinstance(result, dict) and result.get("input_error"):
            payload = {k: v for k, v in result.items() if k != "input_error"}
            return JSONResponse(payload, status_code=400)
        return result

    # ------------------------------------------------------------------ #
    # GET /v1/library/status — root, index health, counts
    # ------------------------------------------------------------------ #
    @app.get("/v1/library/status")
    def library_status() -> dict[str, Any]:
        return library().status()

    # ------------------------------------------------------------------ #
    # GET /v1/library/assets — every indexed entry
    # ------------------------------------------------------------------ #
    @app.get("/v1/library/assets")
    def library_assets(
        include_disabled: bool = True, include_hidden: bool = False
    ) -> dict[str, Any]:
        return {
            "ok": True,
            "assets": library().assets(
                include_disabled=include_disabled, include_hidden=include_hidden
            ),
        }

    # ------------------------------------------------------------------ #
    # GET /v1/library/assets/{asset_id}/{version}/raw-bytes — read-only
    # raw .kdna bytes for INSTALLED UNPROTECTED assets only (for zero-
    # subprocess Browser Web Worker reading). Protected/encrypted assets
    # ALWAYS fail closed with HTTP 403 protected_asset_raw_bytes_forbidden.
    # ------------------------------------------------------------------ #
    @app.get("/v1/library/assets/{asset_id}/{version}/raw-bytes")
    def library_asset_raw_bytes(asset_id: str, version: str) -> Response:
        lib = library()
        found = lib.entry(asset_id, version, include_hidden=True)
        if not found.get("ok"):
            return JSONResponse(
                {
                    "ok": False,
                    "code": found.get("code") or "KDNA_LIBRARY_NOT_FOUND",
                    "error": found.get("error") or "asset not found in library",
                },
                status_code=404,
            )
        entry = found["entry"]
        if entry.get("protected") or entry.get("requires_decryption"):
            return JSONResponse(
                {
                    "ok": False,
                    "code": "protected_asset_raw_bytes_forbidden",
                    "error": "raw bytes are forbidden for protected assets",
                },
                status_code=403,
            )
        rel_file = str(entry.get("file") or "")
        if not rel_file or "\x00" in rel_file or Path(rel_file).is_absolute():
            return JSONResponse(
                {
                    "ok": False,
                    "code": "KDNA_LIBRARY_PATH_UNSAFE",
                    "error": "unsafe library asset path",
                },
                status_code=403,
            )
        if lib.assets_dir.is_symlink():
            return JSONResponse(
                {
                    "ok": False,
                    "code": "KDNA_LIBRARY_SYMLINK_REFUSED",
                    "error": "symlink library directories are refused",
                },
                status_code=403,
            )
        cursor = lib.root
        for part in Path(rel_file).parts:
            if part in ("", ".", ".."):
                return JSONResponse(
                    {
                        "ok": False,
                        "code": "KDNA_LIBRARY_PATH_UNSAFE",
                        "error": "unsafe library asset path",
                    },
                    status_code=403,
                )
            cursor = cursor / part
            if cursor.is_symlink():
                return JSONResponse(
                    {
                        "ok": False,
                        "code": "KDNA_LIBRARY_SYMLINK_REFUSED",
                        "error": "symlink asset paths are refused",
                    },
                    status_code=403,
                )
        assets_dir_resolved = lib.assets_dir.resolve()
        resolved = cursor.resolve()
        try:
            resolved.relative_to(assets_dir_resolved)
        except ValueError:
            return JSONResponse(
                {
                    "ok": False,
                    "code": "KDNA_LIBRARY_PATH_UNSAFE",
                    "error": "library asset escapes assets/",
                },
                status_code=403,
            )
        open_flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
        try:
            fd = os.open(resolved, open_flags)
        except OSError as exc:
            if getattr(exc, "errno", None) == errno.ELOOP:
                return JSONResponse(
                    {
                        "ok": False,
                        "code": "KDNA_LIBRARY_SYMLINK_REFUSED",
                        "error": "symlink asset paths are refused",
                    },
                    status_code=403,
                )
            return JSONResponse(
                {
                    "ok": False,
                    "code": "KDNA_LIBRARY_FILE_UNREADABLE",
                    "error": "the installed asset file cannot be read",
                },
                status_code=404,
            )
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode):
                return JSONResponse(
                    {
                        "ok": False,
                        "code": "KDNA_LIBRARY_PATH_UNSAFE",
                        "error": "installed asset is not a regular file",
                    },
                    status_code=403,
                )
            if st.st_size < 1 or st.st_size > MAX_RAW_ASSET_BYTES:
                return JSONResponse(
                    {
                        "ok": False,
                        "code": "KDNA_LIBRARY_FILE_SIZE_LIMIT",
                        "error": "installed asset exceeds raw read size limit",
                    },
                    status_code=413,
                )
            with os.fdopen(fd, "rb") as handle:
                fd = -1
                raw_bytes = handle.read(MAX_RAW_ASSET_BYTES + 1)
        except OSError:
            return JSONResponse(
                {
                    "ok": False,
                    "code": "KDNA_LIBRARY_FILE_UNREADABLE",
                    "error": "the installed asset file cannot be read",
                },
                status_code=404,
            )
        finally:
            if fd >= 0:
                os.close(fd)
        if not raw_bytes or len(raw_bytes) > MAX_RAW_ASSET_BYTES:
            return JSONResponse(
                {
                    "ok": False,
                    "code": "KDNA_LIBRARY_FILE_SIZE_LIMIT",
                    "error": "installed asset exceeds raw read size limit",
                },
                status_code=413,
            )

        # Defense-in-depth: also inspect the live container manifest so an
        # encrypted or malformed .kdna can NEVER leak raw bytes or 500.
        live_manifest = _read_manifest_from_bytes(raw_bytes)
        if not isinstance(live_manifest, dict) or not live_manifest:
            return JSONResponse(
                {
                    "ok": False,
                    "code": "KDNA_LIBRARY_MANIFEST_INVALID",
                    "error": "the installed asset container manifest is missing or unreadable",
                },
                status_code=422,
            )
        live_payload = live_manifest.get("payload")
        if live_payload is not None and not isinstance(live_payload, dict):
            return JSONResponse(
                {
                    "ok": False,
                    "code": "KDNA_LIBRARY_MANIFEST_INVALID",
                    "error": "the installed asset container payload metadata is invalid",
                },
                status_code=422,
            )
        if (
            (isinstance(live_payload, dict) and live_payload.get("encrypted") is True)
            or live_manifest.get("representation_profile") == PROTECTED_REPRESENTATION
            or "encryption" in live_manifest
        ):
            return JSONResponse(
                {
                    "ok": False,
                    "code": "protected_asset_raw_bytes_forbidden",
                    "error": "raw bytes are forbidden for protected assets",
                },
                status_code=403,
            )

        observed_sha = f"sha256:{hashlib.sha256(raw_bytes).hexdigest()}"
        expected_sha = str(entry.get("sha256") or entry.get("asset_sha256") or "")
        if expected_sha.startswith("sha256:") and len(expected_sha) == 71 and observed_sha != expected_sha:
            return JSONResponse(
                {
                    "ok": False,
                    "code": "KDNA_LIBRARY_FILE_CHANGED",
                    "error": "the installed file no longer matches its recorded digest",
                },
                status_code=409,
            )

        safe_name = (
            Path(rel_file).name.replace('"', "").replace("\r", "").replace("\n", "")
            or "asset.kdna"
        )
        return Response(
            content=raw_bytes,
            status_code=200,
            media_type="application/vnd.kdna.asset",
            headers={
                "Cache-Control": "private, no-store",
                "X-Content-Type-Options": "nosniff",
                "X-Kdna-Asset-Sha256": observed_sha,
                "Content-Disposition": f'inline; filename="{safe_name}"',
            },
        )

    # ------------------------------------------------------------------ #
    # POST /v1/library/install — validate → copy in → index
    #   body: {asset, source?}
    # ------------------------------------------------------------------ #
    @app.post("/v1/library/install")
    def library_install(body: dict[str, Any]) -> dict[str, Any]:
        body = body or {}
        asset = body.get("asset", "")
        if not asset:
            return {"ok": False, "error": "missing 'asset' path"}
        return library().install(
            asset,
            source=body.get("source", "local"),
            validator=body.get("validator", "auto"),
        )

    # ------------------------------------------------------------------ #
    # POST /v1/library/author-create — map one Work Studio draft to the
    # native authoring contract, create a new .kdna through the fixed CLI,
    # then install that exact version. No UI call is wired in F2b-1.
    #   body: {draft, language, asset_id?, author_name?, members?, choice?}
    # ------------------------------------------------------------------ #
    @app.post("/v1/library/author-create")
    def library_author_create(body: dict[str, Any]) -> dict[str, Any]:
        body = body or {}
        draft = body.get("draft")
        if not isinstance(draft, dict):
            return {
                "ok": False,
                "code": "KDNA_AUTHORING_DRAFT_INVALID",
                "error": "missing 'draft' object",
                "stage": "mapping",
                "field": "draft",
                "detail": {},
            }
        return create_from_draft(
            draft,
            language=body.get("language"),
            library=library(),
            asset_id=body.get("asset_id"),
            author_name=body.get("author_name"),
            members=body.get("members"),
            choice=body.get("choice"),
        )

    # ------------------------------------------------------------------ #
    # POST /v1/library/author-revise — revise one installed real asset via
    # source-open/source-pack into a new version. No UI call is wired yet.
    #   body: {draft, asset_id, base_version, language, choice?}
    # ------------------------------------------------------------------ #
    @app.post("/v1/library/author-revise")
    def library_author_revise(body: dict[str, Any]) -> dict[str, Any]:
        body = body or {}
        draft = body.get("draft")
        if not isinstance(draft, dict):
            return {
                "ok": False,
                "code": "KDNA_REVISION_DRAFT_INVALID",
                "error": "missing 'draft' object",
                "stage": "revision",
                "field": "draft",
                "detail": {},
            }
        asset_id = body.get("asset_id", "")
        base_version = body.get("base_version", "")
        existing = (
            library().entry(asset_id, base_version)
            if asset_id and base_version else {"ok": False}
        )
        if existing.get("ok") and (existing.get("entry") or {}).get("protected"):
            return protection().revise_personal(
                draft,
                asset_id=asset_id,
                base_version=base_version,
                language=body.get("language"),
                choice=body.get("choice"),
                note=body.get("note"),
                password=body.get("password"),
                recovery_code=body.get("recovery_code"),
                slot_index=body.get("slot_index"),
                use_device_key=body.get("use_device_key"),
            )
        return revise_from_draft(
            draft,
            asset_id=asset_id,
            base_version=base_version,
            language=body.get("language"),
            library=library(),
            choice=body.get("choice"),
            note=body.get("note"),
        )

    # ------------------------------------------------------------------ #
    # POST /v1/library/protected-create — F4-2a backend lifecycle. Creates a
    # password-protected personal judgment (neutral plaintext metadata). No
    # personal-gift UI is wired; the recovery code is returned exactly once.
    #   body: {draft, language, asset_id?, choice?, recovery?, kdf_profile?,
    #          visibility?}
    # ------------------------------------------------------------------ #
    @app.post("/v1/library/protected-create")
    def library_protected_create(body: dict[str, Any]) -> dict[str, Any]:
        body = body or {}
        draft = body.get("draft")
        if not isinstance(draft, dict):
            return JSONResponse({
                "ok": False,
                "code": "KDNA_PROTECTION_DRAFT_INVALID",
                "error": "missing 'draft' object",
                "stage": "mapping",
                "field": "draft",
            }, status_code=400)
        if "recovery" in body and type(body.get("recovery")) is not bool:
            return JSONResponse({
                "ok": False,
                "code": "KDNA_PROTECTION_BOOLEAN_INVALID",
                "error": "recovery must be a boolean",
                "field": "recovery",
            }, status_code=400)
        return protected_response(protection().create_personal(
            draft,
            language=body.get("language"),
            asset_id=body.get("asset_id"),
            choice=body.get("choice"),
            # F4-2b personal creation defaults to two slots; pass false only
            # for an explicit one-slot flow (add_recovery can add it later).
            recovery=body.get("recovery", True),
            kdf_profile=body.get("kdf_profile", "scrypt-sha256"),
            visibility=body.get("visibility", "hidden"),
            label=body.get("label"),
        ))

    # ------------------------------------------------------------------ #
    # POST /v1/library/protected-read — password read through the protected
    # contract. Without a password/code the device key is read from Keychain.
    #   body: {asset_id, version?, mode?, selection?, handle?, budget?,
    #          password?, recovery_code?, slot_index?}
    # ------------------------------------------------------------------ #
    @app.post("/v1/library/protected-read")
    def library_protected_read(body: dict[str, Any]) -> dict[str, Any]:
        body = body or {}
        asset_id = body.get("asset_id", "")
        if not asset_id:
            return JSONResponse({
                "ok": False,
                "code": "KDNA_PROTECTION_ASSET_ID_INVALID",
                "error": "missing 'asset_id'",
                "field": "asset_id",
            }, status_code=400)
        return protected_response(protection().read_protected(
            asset_id,
            version=body.get("version"),
            mode=body.get("mode", "catalog"),
            selection=body.get("selection"),
            handle=body.get("handle"),
            budget=body.get("budget", 1_000_000),
            password=body.get("password"),
            recovery_code=body.get("recovery_code"),
            slot_index=body.get("slot_index"),
        ))

    # ------------------------------------------------------------------ #
    # POST /v1/library/protected-revise — revise a protected asset into a new
    # protected version. Two-slot assets require the recovery code when opened
    # with the device key.
    #   body: {draft, asset_id, base_version, language, choice?, note?,
    #          password?, recovery_code?, slot_index?}
    # ------------------------------------------------------------------ #
    @app.post("/v1/library/protected-revise")
    def library_protected_revise(body: dict[str, Any]) -> dict[str, Any]:
        body = body or {}
        draft = body.get("draft")
        if not isinstance(draft, dict):
            return JSONResponse({
                "ok": False,
                "code": "KDNA_PROTECTION_DRAFT_INVALID",
                "error": "missing 'draft' object",
                "stage": "mapping",
                "field": "draft",
            }, status_code=400)
        return protected_response(protection().revise_personal(
            draft,
            asset_id=body.get("asset_id", ""),
            base_version=body.get("base_version", ""),
            language=body.get("language"),
            choice=body.get("choice"),
            note=body.get("note"),
            password=body.get("password"),
            recovery_code=body.get("recovery_code"),
            slot_index=body.get("slot_index"),
            use_device_key=body.get("use_device_key"),
        ))

    # ------------------------------------------------------------------ #
    # POST /v1/library/protected-inspect — passwordless inspect of a local
    # protected .kdna (identity, A/C/E, slots; no title/summary).
    #   body: {path}
    # ------------------------------------------------------------------ #
    @app.post("/v1/library/protected-inspect")
    def library_protected_inspect(body: dict[str, Any]) -> Any:
        body = body or {}
        if not body.get("path"):
            return JSONResponse({
                "ok": False,
                "code": "KDNA_PROTECTION_PATH_INVALID",
                "error": "missing 'path'",
                "field": "path",
            }, status_code=400)
        return protected_response(protection().inspect_protected(body.get("path")))

    # ------------------------------------------------------------------ #
    # POST /v1/library/pick-file — OS file picker opened by the local sidecar
    # (a browser GUI cannot obtain absolute paths from a web file dialog).
    #   returns {ok, path} or {ok:false, canceled:true}
    # ------------------------------------------------------------------ #
    @app.post("/v1/library/pick-file")
    async def library_pick_file() -> dict[str, Any]:
        import asyncio

        if manager is None:
            return {"ok": False, "error": "no local picker available"}
        return await asyncio.to_thread(manager.pick_native_file, "kdna")

    # ------------------------------------------------------------------ #
    # POST /v1/library/protected-import — inspect, verify credential before
    # installing; imports recovery-slot backups or re-wraps external single-
    # slot password .kdna files into Work's two-slot vault (device + recovery)
    # with zero plaintext written to disk.
    #   body: {path, recovery_code?, password?, slot_index?, visibility?,
    #          label?, kdf_profile?, rewrap_to_vault?}
    # ------------------------------------------------------------------ #
    @app.post("/v1/library/protected-import")
    def library_protected_import(body: dict[str, Any]) -> Any:
        body = body or {}
        if not body.get("path"):
            return JSONResponse({
                "ok": False,
                "code": "KDNA_PROTECTION_PATH_INVALID",
                "error": "missing 'path'",
                "field": "path",
            }, status_code=400)
        result = protection().import_protected(
            body.get("path"),
            recovery_code=body.get("recovery_code"),
            password=body.get("password"),
            slot_index=body.get("slot_index"),
            visibility=body.get("visibility", "hidden"),
            label=body.get("label"),
            kdf_profile=body.get("kdf_profile"),
            rewrap_to_vault=body.get("rewrap_to_vault"),
        )
        if isinstance(result, dict) and result.get("input_error"):
            payload = {k: v for k, v in result.items() if k != "input_error"}
            return JSONResponse(payload, status_code=400)
        if isinstance(result, dict) and result.get("code") == "KDNA_PROTECTION_AUTHENTICATION_FAILED":
            return JSONResponse(result, status_code=403)
        return result

    # ------------------------------------------------------------------ #
    # POST /v1/library/protected-replace-recovery — device-key authorized
    # new version [device, new recovery]; old code fails on the new version.
    #   body: {asset_id, base_version}
    # ------------------------------------------------------------------ #
    @app.post("/v1/library/protected-replace-recovery")
    def library_protected_replace_recovery(body: dict[str, Any]) -> Any:
        body = body or {}
        if not body.get("asset_id") or not body.get("base_version"):
            return JSONResponse({
                "ok": False,
                "code": "KDNA_PROTECTION_INPUT_INVALID",
                "error": "asset_id and base_version are required",
                "field": "asset_id/base_version",
            }, status_code=400)
        return protected_response(protection().replace_recovery(
            body.get("asset_id"), body.get("base_version")
        ))

    # ------------------------------------------------------------------ #
    # POST /v1/library/protected-add-recovery — one-slot → new version
    # [device, new recovery], device-key authorized.
    #   body: {asset_id, base_version}
    # ------------------------------------------------------------------ #
    @app.post("/v1/library/protected-add-recovery")
    def library_protected_add_recovery(body: dict[str, Any]) -> Any:
        body = body or {}
        if not body.get("asset_id") or not body.get("base_version"):
            return JSONResponse({
                "ok": False,
                "code": "KDNA_PROTECTION_INPUT_INVALID",
                "error": "asset_id and base_version are required",
                "field": "asset_id/base_version",
            }, status_code=400)
        return protected_response(protection().add_recovery(
            body.get("asset_id"), body.get("base_version")
        ))

    # ------------------------------------------------------------------ #
    # POST /v1/library/protected-bind-device — recovery-code authorized
    # new version [new device, same recovery]; no old device key needed.
    #   body: {asset_id, base_version, recovery_code, slot_index?}
    # ------------------------------------------------------------------ #
    @app.post("/v1/library/protected-bind-device")
    def library_protected_bind_device(body: dict[str, Any]) -> Any:
        body = body or {}
        if not body.get("asset_id") or not body.get("base_version") or not body.get("recovery_code"):
            return JSONResponse({
                "ok": False,
                "code": "KDNA_PROTECTION_INPUT_INVALID",
                "error": "asset_id, base_version and recovery_code are required",
                "field": "asset_id/base_version/recovery_code",
            }, status_code=400)
        return protected_response(protection().bind_device(
            body.get("asset_id"),
            body.get("base_version"),
            recovery_code=body.get("recovery_code"),
            slot_index=body.get("slot_index"),
        ))

    # ------------------------------------------------------------------ #
    # POST /v1/library/visibility — hide/restore an entry (file stays put)
    #   body: {asset_id, visibility: "visible"|"hidden", version?}
    # ------------------------------------------------------------------ #
    @app.post("/v1/library/visibility")
    def library_visibility(body: dict[str, Any]) -> dict[str, Any]:
        body = body or {}
        asset_id = body.get("asset_id", "")
        if not asset_id:
            return JSONResponse({
                "ok": False,
                "code": "KDNA_PROTECTION_ASSET_ID_INVALID",
                "error": "missing 'asset_id'",
                "field": "asset_id",
            }, status_code=400)
        visibility = body.get("visibility", "")
        if visibility not in ("visible", "hidden"):
            return JSONResponse({
                "ok": False,
                "code": "KDNA_PROTECTION_VISIBILITY_INVALID",
                "error": "visibility must be visible or hidden",
                "field": "visibility",
            }, status_code=400)
        return library().set_visibility(asset_id, visibility, body.get("version"))

    # ------------------------------------------------------------------ #
    # POST /v1/library/native-read — read an installed asset through the
    # exact native CLI contract (catalog / exact_selection). Read-only.
    #   body: {asset_id, version?, mode?, selection?, budget?, catalog_asset_sha256?}
    # ------------------------------------------------------------------ #
    @app.post("/v1/library/native-read")
    def library_native_read(body: dict[str, Any]) -> dict[str, Any]:
        body = body or {}
        asset_id = body.get("asset_id", "")
        if not asset_id:
            return {"ok": False, "error": "missing 'asset_id'"}
        budget = body.get("budget", 1_000_000)
        if isinstance(budget, str) and budget.isdigit():
            budget = int(budget)
        if "catalog_asset_sha256" in body:
            # Passive task titles do not unlock a replacement protected file or
            # record a new library read. The plain catalog still verifies the source.
            return library().native_read(
                asset_id, version=body.get("version"), mode=body.get("mode") or "catalog", budget=budget,
                catalog_asset_sha256=body["catalog_asset_sha256"] or "",
            )
        existing = library().entry(asset_id, body.get("version"))
        if existing.get("ok") and (existing.get("entry") or {}).get("protected"):
            return protected_response(protection().read_protected(
                asset_id,
                version=body.get("version"),
                mode=body.get("mode", "catalog"),
                selection=body.get("selection"),
                handle=body.get("handle"),
                budget=body.get("budget", 1_000_000),
                password=body.get("password"),
                recovery_code=body.get("recovery_code"),
                slot_index=body.get("slot_index"),
            ))
        return library().native_read(
            asset_id,
            version=body.get("version"),
            mode=body.get("mode") or "catalog",
            selection=body.get("selection"),
            budget=budget,
        )

    # ------------------------------------------------------------------ #
    # POST /v1/library/uninstall — remove file + index entry
    #   body: {asset_id}
    # ------------------------------------------------------------------ #
    @app.post("/v1/library/uninstall")
    def library_uninstall(body: dict[str, Any]) -> dict[str, Any]:
        asset_id = (body or {}).get("asset_id", "")
        if not asset_id:
            return {"ok": False, "error": "missing 'asset_id'"}
        return library().uninstall(asset_id, (body or {}).get("version"))

    # ------------------------------------------------------------------ #
    # POST /v1/library/state — enable/disable an installed asset
    #   body: {asset_id, state: "enabled"|"disabled"}
    # ------------------------------------------------------------------ #
    @app.post("/v1/library/state")
    def library_state(body: dict[str, Any]) -> dict[str, Any]:
        body = body or {}
        asset_id = body.get("asset_id", "")
        if not asset_id:
            return {"ok": False, "error": "missing 'asset_id'"}
        return library().set_state(
            asset_id, body.get("state", ""), body.get("version")
        )

    # ------------------------------------------------------------------ #
    # GET /v1/library/search?q=&domain=&limit= — domain/keyword retrieval
    # ------------------------------------------------------------------ #
    @app.get("/v1/library/search")
    def library_search(q: str = "", domain: str = "", limit: int = 20) -> dict[str, Any]:
        results = library().search(q=q, domain=domain or None, limit=limit)
        return {"ok": True, "q": q, "domain": domain or None, "results": results}

    # ------------------------------------------------------------------ #
    # GET /v1/library/recommend?q= — the contract-7th-element hook
    # ------------------------------------------------------------------ #
    @app.get("/v1/library/recommend")
    def library_recommend(q: str = "", limit: int = 5) -> dict[str, Any]:
        return library().recommend(q, limit=limit)

    # ------------------------------------------------------------------ #
    # POST /v1/library/reindex — rebuild the index from the files
    # ------------------------------------------------------------------ #
    @app.post("/v1/library/reindex")
    def library_reindex() -> dict[str, Any]:
        return library().reindex(
            protection_inspector=protection().inspect_path
        )

    # ================================================================== #
    # W11 — judgment asset lifecycle + facet archiving (read-only browse,
    # explicit writes; automation actions carry an actor for the soul guard)
    # ================================================================== #

    # ------------------------------------------------------------------ #
    # GET /v1/library/facets?facet=domain|time|frequency|source|soul
    # ------------------------------------------------------------------ #
    @app.get("/v1/library/facets")
    def library_facets(facet: str = "") -> dict[str, Any]:
        return library().facets(facet or None)

    # ------------------------------------------------------------------ #
    # GET /v1/library/to-clean — one-shot assets idle past the threshold
    # ------------------------------------------------------------------ #
    @app.get("/v1/library/to-clean")
    def library_to_clean() -> dict[str, Any]:
        return library().to_clean()

    # ------------------------------------------------------------------ #
    # POST /v1/library/lifecycle {asset_id, lifecycle, confirm_soul?}
    # ------------------------------------------------------------------ #
    @app.post("/v1/library/lifecycle")
    def library_set_lifecycle(body: dict[str, Any]) -> dict[str, Any]:
        b = body or {}
        return library().set_lifecycle(
            b.get("asset_id", ""),
            b.get("lifecycle", ""),
            confirm_soul=bool(b.get("confirm_soul", False)),
            version=b.get("version"),
        )

    # ------------------------------------------------------------------ #
    # POST /v1/library/clean {asset_id} — recoverable trash (one-shot only)
    # ------------------------------------------------------------------ #
    @app.post("/v1/library/clean")
    def library_clean(body: dict[str, Any]) -> dict[str, Any]:
        return library().clean(
            (body or {}).get("asset_id", ""), version=(body or {}).get("version")
        )

    # ------------------------------------------------------------------ #
    # POST /v1/library/restore {asset_id} — bring a cleaned asset back
    # ------------------------------------------------------------------ #
    @app.post("/v1/library/restore")
    def library_restore(body: dict[str, Any]) -> dict[str, Any]:
        return library().restore(
            (body or {}).get("asset_id", ""), version=(body or {}).get("version")
        )

    # ------------------------------------------------------------------ #
    # POST /v1/library/usage {asset_id} — consumption touch (last_used++)
    # ------------------------------------------------------------------ #
    @app.post("/v1/library/usage")
    def library_touch_usage(body: dict[str, Any]) -> dict[str, Any]:
        return library().touch_usage(
            (body or {}).get("asset_id", ""), (body or {}).get("version")
        )

    # ================================================================== #
    # B3 — official vertical judgment packs (build into the library)
    # ================================================================== #

    # ------------------------------------------------------------------ #
    # GET /v1/packs — the bundled official packs (identity only)
    # ------------------------------------------------------------------ #
    @app.get("/v1/packs")
    def packs_list() -> dict[str, Any]:
        return {"ok": True, "packs": _packs.list_packs()}

    # ------------------------------------------------------------------ #
    # GET /v1/packs/{name} — one pack's full read-only detail (私规点 +
    #   measurement baseline). No writes here: install/activate live in the
    #   KDNA panel, not the browser.
    # ------------------------------------------------------------------ #
    @app.get("/v1/packs/{name}")
    def packs_get(name: str) -> dict[str, Any]:
        pack = _packs.load_pack(name)
        if pack is None:
            return {"ok": False, "error": f"unknown official pack: {name}"}
        meta = pack.get("pack") or {}
        asset = pack.get("asset") or {}
        return {
            "ok": True,
            "name": meta.get("name"),
            "vertical": meta.get("vertical"),
            "version": meta.get("version"),
            "asset_id": meta.get("asset_id"),
            "description": meta.get("description"),
            "asset": {
                k: asset.get(k)
                for k in ("title", "highest_question", "axioms", "boundaries",
                          "value_order", "patterns", "summary", "language", "keywords")
            },
            "measurement": pack.get("measurement"),
            "scenario_sha256": _packs.scenario_sha256(pack),
        }

    # ------------------------------------------------------------------ #
    # POST /v1/packs/install — build a pack's .kdna through the real five-gate
    #   pipeline, then install it into the judgment library.
    #   body: {name}  (pack name or asset_id)
    # ------------------------------------------------------------------ #
    @app.post("/v1/packs/install")
    def packs_install(body: dict[str, Any]) -> dict[str, Any]:
        name = (body or {}).get("name", "")
        if not name:
            return {"ok": False, "error": "missing 'name'"}
        pack = _packs.load_pack(name)
        if pack is None:
            return {"ok": False, "error": f"unknown official pack: {name}"}
        meta = pack.get("pack") or {}
        asset_id = meta.get("asset_id")
        # Idempotent reinstall: kdna_core.create is NOT byte-deterministic
        # (timestamps move), so rebuilding an already-installed pack would trip
        # the library's version-collision guard even though the judgment content
        # is unchanged. Official packs are fixed content — if the asset is already
        # in the library, report it present instead of rebuilding into a collision.
        existing = next(
            (e for e in library().assets() if e.get("asset_id") == asset_id), None
        )
        if existing is not None:
            return {
                "ok": True,
                "already_present": True,
                "pack": meta.get("name"),
                "vertical": meta.get("vertical"),
                "asset_id": asset_id,
                "entry": existing,
            }
        with tempfile.TemporaryDirectory(prefix="pack-build-") as td:
            out = str(Path(td) / f"{meta.get('name', 'pack')}.kdna")
            built = _packs.build_pack_asset(pack, out)
            if not built.get("ok"):
                return {"ok": False, "error": "pack build failed", "detail": built}
            installed = library().install(out, source="official-pack")
        if not installed.get("ok"):
            return installed
        return {
            "ok": True,
            "pack": meta.get("name"),
            "vertical": meta.get("vertical"),
            "asset_id": asset_id,
            "entry": installed.get("entry"),
        }
