"""KDNA REST endpoints for the GUI asset panel (Phase 3).

Exposes read-only KDNA operations (status / asset listing / inspect / validate /
plan-load / load) over HTTP so the React front-end can render a judgment-asset
browser without going through the agent loop.

Backend: uses the unified ``kdna_core`` module (Python Core first, CLI fallback).

Write operations (pack / unpack / studio) remain agent-only — they require
approval gating that the REST layer doesn't provide.

Mounted into the FastAPI app via ``register_kdna_routes(app, manager)`` — a
single call in ``app.py`` keeps the upstream diff minimal.
"""

from __future__ import annotations

import os
import shutil
import stat
from pathlib import Path
from typing import Any, Optional

from fastapi.responses import JSONResponse

from ..tools import kdna_core as _core
from ..tools import kdna_native as _native
from ..tools import kdna_notes as _notes
from ..tools.kdna_activation import KdnaActivationStore
from .. import kdna_mcp as _mcp
from .. import kdna_draft as _draft
from .. import kdna_extract as _extract
from .. import kdna_interview as _interview
from ..kdna_signals import SignalStore
from ..mcp.config import read_global as _read_global_mcp
from ..secrets import state_dir

# How deep to scan for .kdna files (avoid traversing huge trees).
_SCAN_DEPTH = 3
_SCAN_LIMIT = 200

# Bundled first-run sample asset (shipped with the app). The GUI's welcome
# screen offers to copy it into the workspace so a brand-new user has something
# real to consume in one click. Frozen builds archive the Python code into
# base_library.zip, so __file__-relative resolution lands inside the zip —
# resolve via sys._MEIPASS when frozen (the spec stages data/samples there).
import sys as _sys

if getattr(_sys, "frozen", False):
    _SAMPLE_DIR = Path(_sys._MEIPASS) / "coworker" / "data" / "samples"  # type: ignore[attr-defined]
else:
    _SAMPLE_DIR = Path(__file__).resolve().parent.parent / "data" / "samples"
_SAMPLE_NAME = "kdna-whitepaper-1.0.2.zh-CN.kdna"
_SAMPLE_NAME_EN = "kdna-whitepaper-1.0.2.en.kdna"


def sample_source_path(lang: str = "zh-CN") -> Optional[Path]:
    """The bundled built-in starter sample asset path (bilingual KDNA Whitepaper 1.0.2)."""
    from .library_routes import find_bundled_encyclopedia_file

    _, found = find_bundled_encyclopedia_file(lang or "zh-CN")
    if found is not None and found.is_file():
        return found
    filename = _SAMPLE_NAME_EN if str(lang or "").strip().lower() == "en" else _SAMPLE_NAME
    src = _SAMPLE_DIR / filename
    return src if src.is_file() else None


def _bad_path_response(
    message: str, *, error: str = "KDNA_PATH_INVALID"
) -> JSONResponse:
    return JSONResponse(
        {"ok": False, "error": error, "message": message},
        status_code=400,
    )


def _validate_raw_path(
    raw: Any, *, field: str = "asset"
) -> tuple[Optional[str], Optional[JSONResponse]]:
    if not isinstance(raw, str) or not raw.strip():
        return None, _bad_path_response(f"invalid '{field}' path")
    if "\x00" in raw or any(ord(ch) < 32 or ord(ch) == 127 for ch in raw):
        return None, _bad_path_response(
            f"invalid '{field}' path: NUL bytes and control characters are forbidden"
        )
    return raw, None


def _resolve_route_abs(
    raw: Any, workspace: Optional[str], *, field: str = "asset"
) -> tuple[Optional[str], Optional[JSONResponse]]:
    val, err = _validate_raw_path(raw, field=field)
    if err is not None or val is None:
        return None, err
    try:
        return _core._abs(workspace, val), None
    except (ValueError, OSError) as exc:
        return None, _bad_path_response(f"invalid '{field}' path: {exc}")


def _normalize_darwin_firmlink(path: Path) -> Path:
    if _sys.platform != "darwin":
        return path
    parts = path.parts
    if len(parts) >= 2 and parts[0] == "/" and parts[1] in ("tmp", "var", "etc"):
        root_link = Path("/", parts[1])
        try:
            st = os.lstat(root_link)
            if (
                stat.S_ISLNK(st.st_mode)
                and st.st_uid == 0
                and os.readlink(root_link) == f"private/{parts[1]}"
            ):
                return Path("/private", parts[1], *parts[2:])
        except OSError:
            pass
    return path


def _scan_components_for_symlink(abs_cand: Path) -> bool:
    """Walk every existing component along ``abs_cand`` without collapsing ``..``."""
    abs_cand = _normalize_darwin_firmlink(abs_cand)
    anchor = abs_cand.anchor
    cur = Path(anchor) if anchor else Path(".")
    parts = abs_cand.parts[1:] if anchor else abs_cand.parts
    for part in parts:
        if part in ("", "."):
            continue
        cur = cur / part
        try:
            st = os.lstat(cur)
        except (FileNotFoundError, NotADirectoryError):
            continue
        except OSError:
            return True
        if stat.S_ISLNK(st.st_mode):
            return True
    return False


def _scan_collapsed_components_for_symlink(abs_cand: Path) -> bool:
    """Walk components with a lexical ``..`` stack so ``nonexistent/../<sym>`` cannot bypass."""
    abs_cand = _normalize_darwin_firmlink(abs_cand)
    anchor = abs_cand.anchor
    base = Path(anchor) if anchor else Path(".")
    parts = abs_cand.parts[1:] if anchor else abs_cand.parts
    stack: list[str] = []
    for part in parts:
        if part in ("", "."):
            continue
        if part == "..":
            if stack:
                stack.pop()
            continue
        stack.append(part)
        cur = _normalize_darwin_firmlink(base.joinpath(*stack))
        try:
            st = os.lstat(cur)
        except (FileNotFoundError, NotADirectoryError):
            continue
        except OSError:
            return True
        if stat.S_ISLNK(st.st_mode):
            return True
    return False


def _path_has_symlink_component(candidate: Path) -> bool:
    """Return True if any existing component along ``candidate`` (raw OR ``..``-collapsed) is a symlink."""
    abs_cand = candidate if candidate.is_absolute() else Path(os.getcwd()) / candidate
    if _scan_components_for_symlink(abs_cand):
        return True
    if ".." in abs_cand.parts and _scan_collapsed_components_for_symlink(abs_cand):
        return True
    return False


def _resolve_contained_path(
    raw: Any,
    allowed_roots: list[tuple[Path, bool]],
    *,
    base_dir: Optional[Path],
    field: str,
) -> tuple[Optional[Path], Optional[JSONResponse]]:
    """Validate and resolve a write/chmod target, requiring strict containment & zero symlinks."""
    val, err = _validate_raw_path(raw, field=field)
    if err is not None or val is None:
        return None, err
    try:
        candidate = Path(val).expanduser()
        if not candidate.is_absolute():
            if base_dir is None:
                return None, _bad_path_response(
                    f"cannot resolve relative '{field}' without a workspace"
                )
            candidate = base_dir / candidate
        if _path_has_symlink_component(candidate):
            return None, _bad_path_response(
                f"'{field}' must not traverse or target a symbolic link",
                error="KDNA_PATH_SYMLINK_FORBIDDEN",
            )
        resolved = candidate.resolve()
    except (ValueError, OSError) as exc:
        return None, _bad_path_response(f"invalid '{field}' path: {exc}")

    for root, allow_equal in allowed_roots:
        try:
            root_resolved = root.expanduser().resolve()
        except (ValueError, OSError):
            continue
        if resolved.is_relative_to(root_resolved) and (
            allow_equal or resolved != root_resolved
        ):
            return resolved, None

    return None, _bad_path_response(
        f"'{field}' must stay inside the active workspace or app-private host directory",
        error="KDNA_PATH_OUTSIDE_WORKSPACE",
    )


def install_sample_to(workspace: str, *, lang: str = "zh-CN") -> dict[str, Any]:
    """Copy the bundled bilingual Whitepaper 1.0.2 into ``<workspace>/kdna-samples`` (idempotent)."""
    src = sample_source_path(lang)
    if src is None:
        return {"ok": False, "error": "sample asset not bundled"}
    try:
        ws_root = Path(workspace).expanduser().resolve()
    except (ValueError, OSError) as exc:
        return {"ok": False, "error": "KDNA_PATH_INVALID", "message": str(exc)}
    dest_dir = ws_root / "kdna-samples"
    dest = dest_dir / src.name
    if dest_dir.is_symlink() or dest.is_symlink():
        return {
            "ok": False,
            "error": "KDNA_PATH_SYMLINK_FORBIDDEN",
            "message": "refusing to install sample through a symbolic link",
        }
    try:
        if not dest.resolve().is_relative_to(ws_root):
            return {
                "ok": False,
                "error": "KDNA_PATH_OUTSIDE_WORKSPACE",
                "message": "sample destination escapes workspace",
            }
    except (ValueError, OSError) as exc:
        return {"ok": False, "error": "KDNA_PATH_INVALID", "message": str(exc)}
    if dest.exists():
        return {"ok": True, "path": str(dest), "already_present": True}
    try:
        dest_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dest)
    except Exception as exc:
        return {"ok": False, "error": f"failed to install sample: {exc}"}
    return {"ok": True, "path": str(dest), "already_present": False}


def _find_assets(root: str) -> list[dict[str, Any]]:
    """Shallow-scan a workspace for .kdna files, returning lightweight metadata."""
    base = Path(root)
    results: list[dict[str, Any]] = []

    def _walk(directory: Path, depth: int) -> None:
        if depth > _SCAN_DEPTH or len(results) >= _SCAN_LIMIT:
            return
        try:
            entries = sorted(directory.iterdir())
        except PermissionError:
            return
        for entry in entries:
            if len(results) >= _SCAN_LIMIT:
                return
            if entry.name.startswith("."):
                continue
            if entry.is_file() and entry.suffix == ".kdna":
                stat = entry.stat()
                results.append(
                    {
                        "path": str(entry),
                        "name": entry.name,
                        "relative": str(entry.relative_to(base)),
                        "size_bytes": stat.st_size,
                    }
                )
            elif entry.is_dir() and not entry.is_symlink():
                _walk(entry, depth + 1)

    _walk(base, 0)
    return results


def register_kdna_routes(app, manager) -> None:
    """Attach KDNA endpoints to the FastAPI app (called once from create_app)."""

    _activation_stores: dict[str, KdnaActivationStore] = {}

    def _ws() -> Optional[str]:
        return manager.current_workspace

    def _activation() -> Optional[KdnaActivationStore]:
        ws = _ws()
        if not ws:
            return None
        store = _activation_stores.get(ws)
        if store is None:
            store = KdnaActivationStore(ws)
            _activation_stores[ws] = store
        return store

    # ------------------------------------------------------------------ #
    # GET /v1/kdna/status — backend availability + workspace info
    # ------------------------------------------------------------------ #
    @app.get("/v1/kdna/status")
    def kdna_status() -> dict[str, Any]:
        ws = _ws()
        native_status = _native.status()
        native_ok = bool(native_status.get("ok"))
        cli_entry: dict[str, Any] = {
            "available": native_ok,
            "command": (
                [native_status["node"], native_status["js"]]
                if native_ok and native_status.get("node") and native_status.get("js")
                else []
            ),
            "cli_version": native_status.get("cli_version"),
            "core_version": native_status.get("core_version"),
            "read_version": native_status.get("read_version"),
            "source": native_status.get("source"),
        }
        if not native_ok:
            cli_entry["error"] = native_status.get("error")
            cli_entry["message"] = native_status.get("message")
        return {
            "workspace": ws,
            "backend": _core.core_status(),
            "native": native_status,
            "cli": {
                "kdna": cli_entry,
            },
        }

    # ------------------------------------------------------------------ #
    # GET /v1/kdna/assets — list .kdna files in the workspace
    # ------------------------------------------------------------------ #
    @app.get("/v1/kdna/assets")
    def kdna_assets() -> dict[str, Any]:
        ws = _ws()
        if not ws:
            return {"assets": [], "workspace": None}
        return {"assets": _find_assets(ws), "workspace": ws}

    # ------------------------------------------------------------------ #
    # POST /v1/kdna/inspect
    # ------------------------------------------------------------------ #
    @app.post("/v1/kdna/inspect")
    def kdna_inspect(body: dict[str, Any]) -> Any:
        ws = _ws()
        asset = body.get("asset", "")
        if asset in ("", None):
            return {"ok": False, "error": "missing 'asset' path"}
        abs_asset, err = _resolve_route_abs(asset, ws, field="asset")
        if err is not None or abs_asset is None:
            return err
        return _core.inspect(abs_asset, workspace=ws)

    # ------------------------------------------------------------------ #
    # POST /v1/kdna/lineage
    # ------------------------------------------------------------------ #
    @app.post("/v1/kdna/lineage")
    def kdna_lineage(body: dict[str, Any]) -> Any:
        ws = _ws()
        asset = body.get("asset", "")
        if asset in ("", None):
            return {"ok": False, "error": "missing 'asset' path"}
        abs_asset, err = _resolve_route_abs(asset, ws, field="asset")
        if err is not None or abs_asset is None:
            return err
        return _core.lineage(abs_asset, workspace=ws)

    # ------------------------------------------------------------------ #
    # GET /v1/kdna/sample — metadata for the bundled bilingual Whitepaper 1.0.2
    # ------------------------------------------------------------------ #
    @app.get("/v1/kdna/sample")
    def kdna_sample(lang: str = "zh-CN") -> dict[str, Any]:
        import hashlib
        from ..tools.kdna_library import _native_manifest

        src = sample_source_path(lang)
        if src is None:
            return {"ok": False, "available": False, "error": "sample asset not bundled"}
        raw = src.read_bytes()
        sha = "sha256:" + hashlib.sha256(raw).hexdigest()
        manifest = _native_manifest(src)
        return {
            "ok": True,
            "available": True,
            "name": src.name,
            "asset_id": manifest.get("asset_id") or "asset:kdna-whitepaper",
            "version": manifest.get("version") or "1.0.2",
            "title": manifest.get("title") or ("KDNA Whitepaper" if lang == "en" else "KDNA 白皮书"),
            "language": "en" if str(lang or "").strip().lower() == "en" else "zh-CN",
            "format_version": manifest.get("format_version") or "0.6.0",
            "sha256": sha,
            "size_bytes": len(raw),
            "info": {
                "ok": True,
                "asset_id": manifest.get("asset_id") or "asset:kdna-whitepaper",
                "version": manifest.get("version") or "1.0.2",
                "title": manifest.get("title") or "",
                "summary": manifest.get("summary") or "",
                "license": manifest.get("license"),
            },
        }

    # ------------------------------------------------------------------ #
    # POST /v1/kdna/sample/install — copy the bundled sample into workspace
    # ------------------------------------------------------------------ #
    @app.post("/v1/kdna/sample/install")
    def kdna_sample_install(lang: str = "zh-CN") -> Any:
        ws = _ws()
        if not ws:
            return {"ok": False, "error": "no workspace configured"}
        res = install_sample_to(ws, lang=lang)
        if not res.get("ok") and res.get("error") in (
            "KDNA_PATH_INVALID",
            "KDNA_PATH_SYMLINK_FORBIDDEN",
            "KDNA_PATH_OUTSIDE_WORKSPACE",
        ):
            return JSONResponse(res, status_code=400)
        return res

    # ------------------------------------------------------------------ #
    # POST /v1/kdna/validate
    # ------------------------------------------------------------------ #
    @app.post("/v1/kdna/validate")
    def kdna_validate(body: dict[str, Any]) -> Any:
        ws = _ws()
        asset = body.get("asset", "")
        if asset in ("", None):
            return {"ok": False, "error": "missing 'asset' path"}
        abs_asset, err = _resolve_route_abs(asset, ws, field="asset")
        if err is not None or abs_asset is None:
            return err
        return _core.validate(abs_asset, runtime=bool(body.get("runtime")), workspace=ws)

    # ------------------------------------------------------------------ #
    # POST /v1/kdna/plan-load
    # ------------------------------------------------------------------ #
    @app.post("/v1/kdna/plan-load")
    def kdna_plan_load(body: dict[str, Any]) -> Any:
        ws = _ws()
        asset = body.get("asset", "")
        if asset in ("", None):
            return {"ok": False, "error": "missing 'asset' path"}
        abs_asset, err = _resolve_route_abs(asset, ws, field="asset")
        if err is not None or abs_asset is None:
            return err
        # password is OPTIONAL and, for licensed-password assets, only moves the
        # plan from "password required" to "password unverified" — it never
        # returns payload content.
        password = body.get("password") if isinstance(body.get("password"), str) else None
        return _core.plan_load(abs_asset, workspace=ws, password=password)

    # ------------------------------------------------------------------ #
    # POST /v1/kdna/load
    # ------------------------------------------------------------------ #
    @app.post("/v1/kdna/load")
    def kdna_load(body: dict[str, Any]) -> Any:
        ws = _ws()
        asset = body.get("asset", "")
        if asset in ("", None):
            return {"ok": False, "error": "missing 'asset' path"}
        abs_asset, err = _resolve_route_abs(asset, ws, field="asset")
        if err is not None or abs_asset is None:
            return err
        # Omitted profile → the consumption-profile switch decides (联动待命),
        # with the old-asset fallback; an explicit profile is honored verbatim.
        profile = body.get("profile")
        if profile is None:
            profile = _core.select_profile(abs_asset, workspace=ws)["profile"]
        # password authorizes a licensed-password asset. Without it the load is
        # denied (fail closed); with a wrong one the Core raises and this never
        # returns payload content.
        password = body.get("password") if isinstance(body.get("password"), str) else None
        return _core.load(abs_asset, profile=profile, workspace=ws, password=password)

    # ================================================================== #
    # Phase 6 — activation lifecycle (file-first, user-authorized)
    # ================================================================== #

    # ------------------------------------------------------------------ #
    # GET /v1/kdna/activation — current activation snapshot
    # ------------------------------------------------------------------ #
    @app.get("/v1/kdna/activation")
    def kdna_activation_status() -> dict[str, Any]:
        store = _activation()
        if store is None:
            return {"ok": True, "workspace": None, "active": None, "assets": []}
        return store.status()

    # ------------------------------------------------------------------ #
    # POST /v1/kdna/activate — run contract + record activation
    #   body: {asset, profile?, confirmed: true}
    #   `confirmed` MUST be true — it records that the user saw the LoadPlan
    #   and explicitly authorized loading. Activation is never silent.
    # ------------------------------------------------------------------ #
    @app.post("/v1/kdna/activate")
    def kdna_activate(body: dict[str, Any]) -> Any:
        store = _activation()
        if store is None:
            return {"ok": False, "error": "no workspace configured"}
        asset = body.get("asset", "")
        if asset in ("", None):
            return {"ok": False, "error": "missing 'asset' path"}
        abs_asset, err = _resolve_route_abs(asset, _ws(), field="asset")
        if err is not None or abs_asset is None:
            return err
        password = body.get("password") if isinstance(body.get("password"), str) else None
        return store.activate(
            abs_asset,
            # Omitted → the consumption-profile switch decides inside activate().
            profile=body.get("profile"),
            confirmed=bool(body.get("confirmed")),
            password=password,
        )

    # ------------------------------------------------------------------ #
    # POST /v1/kdna/deactivate — clear the active asset
    #   body: {asset?}  (omit to deactivate whatever is active)
    # ------------------------------------------------------------------ #
    @app.post("/v1/kdna/deactivate")
    def kdna_deactivate(body: dict[str, Any]) -> Any:
        store = _activation()
        if store is None:
            return {"ok": False, "error": "no workspace configured"}
        raw_asset = body.get("asset")
        if raw_asset not in (None, ""):
            abs_asset, err = _resolve_route_abs(raw_asset, _ws(), field="asset")
            if err is not None or abs_asset is None:
                return err
            return store.deactivate(abs_asset)
        return store.deactivate(None)

    # ------------------------------------------------------------------ #
    # POST /v1/kdna/activation/state — enable/disable/rollback an asset
    #   body: {asset, state: "active" | "disabled"}
    # ------------------------------------------------------------------ #
    @app.post("/v1/kdna/activation/state")
    def kdna_activation_state(body: dict[str, Any]) -> Any:
        store = _activation()
        if store is None:
            return {"ok": False, "error": "no workspace configured"}
        asset = body.get("asset", "")
        state = body.get("state", "")
        if asset in ("", None):
            return {"ok": False, "error": "missing 'asset' path"}
        abs_asset, err = _resolve_route_abs(asset, _ws(), field="asset")
        if err is not None or abs_asset is None:
            return err
        return store.set_state(abs_asset, state)

    # ================================================================== #
    # Phase 6+ — asset creation (full authoring capability)
    # ================================================================== #

    # ------------------------------------------------------------------ #
    # POST /v1/kdna/create — create a new .kdna judgment asset
    #   body: {asset_id, title, axioms, version?, highest_question?, ...}
    #   Builds manifest + CBOR payload, packs, validates. Returns the
    #   created asset path + validation result.
    # ------------------------------------------------------------------ #
    @app.post("/v1/kdna/create")
    def kdna_create(body: dict[str, Any]) -> Any:
        ws = _ws()
        asset_id = body.get("asset_id", "")
        title = body.get("title", "")
        axioms = body.get("axioms", [])
        if not isinstance(asset_id, str) or not isinstance(title, str) or not asset_id or not title:
            return {"ok": False, "error": "asset_id and title are required"}
        if "\x00" in asset_id or "\x00" in title:
            return _bad_path_response("asset_id and title must not contain NUL bytes")
        if not axioms:
            return {"ok": False, "error": "at least one axiom is required"}
        from ..memory.privacy import privacy_blocked

        blocked = privacy_blocked(asset_id)
        if blocked:
            return blocked
        if not ws:
            return _bad_path_response(
                "no workspace configured for asset creation",
                error="KDNA_WORKSPACE_REQUIRED",
            )
        ws_root = Path(ws)
        raw_out = body.get("out")
        if raw_out not in (None, ""):
            resolved_out, out_err = _resolve_contained_path(
                raw_out,
                [(ws_root, False)],
                base_dir=ws_root,
                field="out",
            )
        else:
            safe_name = _core._safe_asset_filename(asset_id)
            resolved_out, out_err = _resolve_contained_path(
                f"{safe_name}.kdna",
                [(ws_root, False)],
                base_dir=ws_root,
                field="out",
            )
        if out_err is not None or resolved_out is None:
            return out_err
        return _core.create(
            asset_id=asset_id,
            title=title,
            version=body.get("version", "0.1.0"),
            asset_type=body.get("asset_type", "domain"),
            axioms=axioms,
            highest_question=body.get("highest_question"),
            boundaries=body.get("boundaries"),
            worldview=body.get("worldview"),
            value_order=body.get("value_order"),
            judgment_role=body.get("judgment_role"),
            summary=body.get("summary"),
            description=body.get("description"),
            language=body.get("language", "en"),
            license_id=body.get("license", "Apache-2.0"),
            keywords=body.get("keywords"),
            creator_name=body.get("creator_name"),
            out=str(resolved_out),
            workspace=ws,
        )

    # ------------------------------------------------------------------ #
    # POST /v1/kdna/create/draft — Wave 2 create-side cold start.
    #   Takes a plain-language intent, returns a structured draft that
    #   pre-fills the create form. AI drafts, the human decides — the draft
    #   is always marked ai_generated and never auto-creates. Degrades to a
    #   template scaffold (honestly labelled) when no LLM is configured.
    # ------------------------------------------------------------------ #
    def _configured_complete() -> tuple[Any, str]:
        """Return (complete_fn, model) only when a real non-empty model and
        callable provider_complete are configured on manager; otherwise (None, '')."""
        raw_model = getattr(manager, "model", "")
        model = raw_model.strip() if isinstance(raw_model, str) else ""
        complete = getattr(manager, "provider_complete", None)
        if not model or not callable(complete):
            return None, ""
        return complete, model

    @app.post("/v1/kdna/create/draft")
    def kdna_create_draft(body: dict[str, Any]) -> dict[str, Any]:
        intent = body.get("intent", "")
        complete, model = _configured_complete()
        return _draft.generate_draft(intent, complete=complete, model=model)

    # POST /v1/kdna/create/extract — Wave 7.4 material -> candidate judgments.
    #   Takes staged note material + intent, returns ordinary-language
    #   candidate cards (ai_generated, human reviews one by one). No template
    #   fallback: without an LLM this is an honest no_llm_configured refusal,
    #   not fabricated candidates.
    @app.post("/v1/kdna/create/extract")
    def kdna_create_extract(body: dict[str, Any]) -> dict[str, Any]:
        complete, model = _configured_complete()
        return _extract.extract_candidates(
            str(body.get("intent", "")),
            body.get("materials"),
            complete=complete,
            model=model,
        )

    # ── Interview mode (Wave 6.2) ────────────────────────────────────────────
    # Structured eliciting over extracted candidates: deterministic gap
    # analysis, verbatim answer integration, template degradation without LLM.
    # Read-only: sessions live in memory, nothing touches disk.

    _interview_store = _interview.InterviewStore()

    @app.post("/v1/kdna/interview/start")
    def kdna_interview_start(body: dict[str, Any]) -> dict[str, Any]:
        complete, model = _configured_complete()
        materials = body.get("materials") or []
        titles = [str(m.get("title", "")) for m in materials if isinstance(m, dict)]
        return _interview.start_interview(
            _interview_store,
            str(body.get("intent", "")),
            titles,
            body.get("candidates") or [],
            complete=complete,
            model=model,
        )

    @app.post("/v1/kdna/interview/answer")
    def kdna_interview_answer(body: dict[str, Any]) -> dict[str, Any]:
        complete, model = _configured_complete()
        return _interview.answer_interview(
            _interview_store,
            str(body.get("session_id", "")),
            str(body.get("answer", "")),
            skip=bool(body.get("skip", False)),
            complete=complete,
            model=model,
        )

    # ── Judgment-in-work signals (Wave 8 evidence loop) ──────────────────────
    # Opt-in (off by default), local-only JSONL, no task content by
    # construction. Summary framing: local usage record, never a quality score.

    def _signals() -> SignalStore:
        return SignalStore(state_dir() / "kdna-work" / "signals")

    @app.get("/v1/kdna/signals/status")
    def kdna_signals_status() -> dict[str, Any]:
        store = _signals()
        return {"ok": True, "enabled": store.enabled(),
                "total_signals": store.summary()["total_signals"]}

    @app.post("/v1/kdna/signals/enable")
    def kdna_signals_enable(body: dict[str, Any]) -> dict[str, Any]:
        return _signals().set_enabled(bool(body.get("enabled", False)))

    @app.post("/v1/kdna/signals/record")
    def kdna_signals_record(body: dict[str, Any]) -> dict[str, Any]:
        return _signals().record(
            str(body.get("asset_id", "")),
            str(body.get("outcome", "")),
            source=str(body.get("source", "user_reported")),
            asset_version=str(body.get("asset_version", "")),
            session_id=str(body.get("session_id", "")),
        )

    @app.get("/v1/kdna/signals/summary")
    def kdna_signals_summary(asset_id: Optional[str] = None) -> dict[str, Any]:
        return _signals().summary(asset_id=asset_id or None)

    @app.get("/v1/kdna/signals/export")
    def kdna_signals_export() -> dict[str, Any]:
        return _signals().export()

    # ── Note sources (Wave 7 materials layer) ────────────────────────────────
    # Read-only access to the user's note apps so the creation flow can start
    # from real material. Same honesty rules as the agent tools in
    # coworker/tools/kdna_notes.py: missing vault / CLI / auth returns a
    # structured, actionable error — never a fabricated empty result.

    @app.get("/v1/kdna/notes/obsidian/vaults")
    def kdna_notes_obsidian_vaults() -> dict[str, Any]:
        vaults = _notes.discover_obsidian_vaults()
        return {"ok": True, "vaults": vaults, "count": len(vaults)}

    @app.post("/v1/kdna/notes/obsidian/list")
    def kdna_notes_obsidian_list(body: dict[str, Any]) -> Any:
        raw_vault = body.get("vault", "")
        if isinstance(raw_vault, str) and "\x00" in raw_vault:
            return _bad_path_response("invalid 'vault' path: NUL byte forbidden")
        vault_dir, err = _notes._resolve_vault(str(raw_vault))
        if err is not None:
            return err
        folder = body.get("folder") or None
        if folder:
            if not isinstance(folder, str) or "\x00" in folder:
                return _bad_path_response("invalid 'folder' path")
            _, dir_err = _notes._resolve_note_dir(vault_dir, folder)
            if dir_err is not None:
                return dir_err
        try:
            limit = int(body.get("limit") or 200)
        except (TypeError, ValueError):
            return _bad_path_response("invalid 'limit' value")
        notes = _notes.list_markdown_notes(vault_dir, folder=folder, limit=limit)
        return {"ok": True, "vault": str(vault_dir), "notes": notes, "count": len(notes)}

    @app.post("/v1/kdna/notes/obsidian/search")
    def kdna_notes_obsidian_search(body: dict[str, Any]) -> Any:
        raw_vault = body.get("vault", "")
        if isinstance(raw_vault, str) and "\x00" in raw_vault:
            return _bad_path_response("invalid 'vault' path: NUL byte forbidden")
        vault_dir, err = _notes._resolve_vault(str(raw_vault))
        if err is not None:
            return err
        try:
            limit = int(body.get("limit") or 50)
        except (TypeError, ValueError):
            return _bad_path_response("invalid 'limit' value")
        hits = _notes.search_notes(vault_dir, str(body.get("query", "")), limit=limit)
        return {"ok": True, "vault": str(vault_dir), "hits": hits, "count": len(hits)}

    @app.post("/v1/kdna/notes/obsidian/read")
    def kdna_notes_obsidian_read(body: dict[str, Any]) -> Any:
        raw_vault = body.get("vault", "")
        raw_path = body.get("path", "")
        if (isinstance(raw_vault, str) and "\x00" in raw_vault) or (
            isinstance(raw_path, str) and "\x00" in raw_path
        ):
            return _bad_path_response("invalid note path: NUL byte forbidden")
        vault_dir, err = _notes._resolve_vault(str(raw_vault))
        if err is not None:
            return err
        return _notes.read_note(vault_dir, str(raw_path))

    @app.get("/v1/kdna/notes/feishu/status")
    def kdna_notes_feishu_status() -> dict[str, Any]:
        return _notes.feishu_status()

    @app.post("/v1/kdna/notes/feishu/fetch")
    def kdna_notes_feishu_fetch(body: dict[str, Any]) -> dict[str, Any]:
        return _notes.feishu_fetch_doc(
            str(body.get("doc", "")), doc_format=str(body.get("doc_format", "markdown"))
        )

    @app.post("/v1/kdna/notes/feishu/search")
    def kdna_notes_feishu_search(body: dict[str, Any]) -> dict[str, Any]:
        return _notes.feishu_search_docs(
            str(body.get("query", "")), limit=int(body.get("limit") or 15)
        )

    # ── KDNA MCP bridge (Phase 8) ────────────────────────────────────────────
    # Host-side completeness for the official three-tool workspace server. The
    # server is a Development Preview (not npm-installable yet) and the consent
    # document must come from the official CLI `host-consent` broker — so these
    # endpoints prepare/verify the Host side honestly rather than fabricate a
    # connection. See coworker/kdna_mcp.py for the normative constraints.

    def _default_host_dir() -> Path:
        return state_dir() / "kdna-host"

    @app.get("/v1/kdna/mcp/readiness")
    def kdna_mcp_readiness() -> dict[str, Any]:
        """Honest, read-only readiness probe (never connects, never writes)."""
        return _mcp.assess_readiness(_ws())

    @app.post("/v1/kdna/mcp/host-dir")
    def kdna_mcp_host_dir(body: dict[str, Any]) -> Any:
        """Prepare the mode-0700 Host-private dir; returns the consent-file path.

        Does NOT create the consent file — the official CLI broker must derive it.
        Enforces strict containment within the app-private host directory or active
        workspace (rejecting external paths, symlinks, and NUL bytes with HTTP 400).
        """
        default_host = _default_host_dir()
        ws = _ws()
        raw_base = body.get("base")
        if raw_base in (None, ""):
            target_dir, err = _resolve_contained_path(
                str(default_host),
                [(default_host, True)],
                base_dir=None,
                field="base",
            )
        else:
            allowed_roots: list[tuple[Path, bool]] = [(default_host, True)]
            if ws:
                allowed_roots.append((Path(ws), False))
            target_dir, err = _resolve_contained_path(
                raw_base,
                allowed_roots,
                base_dir=Path(ws) if ws else default_host,
                field="base",
            )
        if err is not None or target_dir is None:
            return err
        if target_dir.exists() and not target_dir.is_dir():
            return _bad_path_response(
                "host directory path is occupied by a non-directory file",
                error="KDNA_PATH_NOT_A_DIRECTORY",
            )
        try:
            return _mcp.prepare_host_dir(str(target_dir))
        except (FileExistsError, NotADirectoryError) as exc:
            return _bad_path_response(
                f"cannot prepare host directory: {exc}",
                error="KDNA_PATH_NOT_A_DIRECTORY",
            )

    @app.post("/v1/kdna/mcp/install")
    def kdna_mcp_install(body: dict[str, Any]) -> Any:
        """Build + register the kdna MCP server entry in the global MCP store.

        Explicit and user-driven (never auto-copied). Refuses unless the consent
        file already exists (produced by the CLI broker) — kdna work will not
        handcraft consent. Refuses if the server is not installable.
        """
        ws = _ws()
        default_host = _default_host_dir()
        raw_ws_root = body.get("workspace_root")
        if raw_ws_root not in (None, ""):
            if ws:
                ws_checked, ws_err = _resolve_contained_path(
                    raw_ws_root, [(Path(ws), True)], base_dir=Path(ws), field="workspace_root"
                )
                if ws_err is not None or ws_checked is None:
                    return ws_err
                workspace_root = str(ws_checked)
            else:
                ws_abs, ws_err = _resolve_route_abs(raw_ws_root, None, field="workspace_root")
                if ws_err is not None or ws_abs is None:
                    return ws_err
                workspace_root = ws_abs
        else:
            workspace_root = ws

        raw_host_dir = body.get("host_dir")
        allowed_host_roots: list[tuple[Path, bool]] = [(default_host, True)]
        if ws:
            allowed_host_roots.append((Path(ws), False))
        if raw_host_dir not in (None, ""):
            hd_checked, hd_err = _resolve_contained_path(
                raw_host_dir,
                allowed_host_roots,
                base_dir=Path(ws) if ws else default_host,
                field="host_dir",
            )
            if hd_err is not None or hd_checked is None:
                return hd_err
            host_dir = str(hd_checked)
        else:
            host_dir = str(default_host)

        raw_consent = body.get("consent_file")
        if raw_consent not in (None, ""):
            cf_checked, cf_err = _resolve_contained_path(
                raw_consent,
                allowed_host_roots,
                base_dir=Path(host_dir),
                field="consent_file",
            )
            if cf_err is not None or cf_checked is None:
                return cf_err
            consent_file = str(cf_checked)
        else:
            consent_file = str(Path(host_dir) / "processing-consent.json")

        readiness = _mcp.assess_readiness(ws)
        if not readiness["installable"]:
            return {
                "ok": False,
                "error": "the official three-tool MCP server is not installable yet",
                "readiness": readiness,
            }

        if not workspace_root:
            return {"ok": False, "error": "no workspace root available"}

        if not Path(consent_file).expanduser().is_file():
            return {
                "ok": False,
                "error": (
                    "processing-consent file not found. It must be produced by the "
                    "official `kdna host-consent` broker from trusted attachment/"
                    "LoadPlan facts — kdna work does not handcraft it."
                ),
                "expected_consent_file": str(Path(consent_file).expanduser().resolve()),
            }

        server_bin = body.get("server_bin") or readiness.get("server_bin")
        use_npx = bool(body.get("use_npx", readiness.get("use_npx", False)))
        try:
            config = _mcp.install(
                workspace_root=workspace_root,
                server_bin=server_bin,
                consent_file=consent_file,
                host_id=body.get("host_id", _mcp.DEFAULT_HOST_ID),
                server_name=body.get("server_name", _mcp.DEFAULT_SERVER_NAME),
                use_npx=use_npx,
                requires_approval=bool(body.get("requires_approval", True)),
            )
        except _mcp.KdnaMcpConfigError as exc:
            return {"ok": False, "error": str(exc)}
        return {"ok": True, "config": config, "server_name": _mcp.DEFAULT_SERVER_NAME}

    @app.get("/v1/kdna/mcp/status")
    def kdna_mcp_status() -> dict[str, Any]:
        """Whether the kdna server is configured + its live connection status."""
        name = _mcp.DEFAULT_SERVER_NAME
        configured = name in _read_global_mcp()
        entry: Optional[dict[str, Any]] = None
        for srv in manager.list_mcp():
            if srv.get("name") == name:
                entry = srv
                break
        return {
            "configured": configured,
            "server_name": name,
            "connection": entry,  # status / tool_count / last_error (None if absent)
        }

    @app.post("/v1/kdna/mcp/verify")
    async def kdna_mcp_verify(body: dict[str, Any]) -> dict[str, Any]:
        """Connect the configured kdna server and assert the exact three-tool boundary."""
        name = body.get("server_name", _mcp.DEFAULT_SERVER_NAME)
        result = await manager.mcp_tools(name)
        if not result.get("ok"):
            return {
                "ok": False,
                "error": result.get("error", "connection failed"),
                "connected": False,
            }
        tool_names = [t["name"] for t in result.get("tools", [])]
        boundary = _mcp.verify_tools(tool_names)
        return {
            "ok": boundary["ok"],
            "connected": True,
            "boundary": boundary,
            "tools": result.get("tools", []),
        }
