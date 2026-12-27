"""Modular FastAPI routes for the KDNA Creation & Revision Studio.

Mount once in ``coworker.server.app.create_app``::

    from .creation_studio_routes import register_creation_studio_routes
    register_creation_studio_routes(app, manager)
"""

from __future__ import annotations

import asyncio
import base64
import json
import uuid
from pathlib import Path
from typing import Any, Callable, Optional

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse

from ..kdna_creation_studio import (
    ADOPTION_STATES,
    DRAFT_ANSWER_KINDS,
    EPISTEMIC_MODES,
    CreationAgent,
    CreationStudioStore,
    _normalize_exceptions_arg,
    authorize_research,
    compile_preview_kdna,
    create_studio_session,
    delete_material,
    format_work_session_transcript,
    generate_stage_a,
    get_studio_health,
    ingest_feedback_materials,
    ingest_git_materials,
    ingest_material,
    iterate_from_vault,
    lock_stage_a,
    patch_stage_a,
    publish_session,
    restore_message_raw_text,
    run_stage_b_triage,
    run_studio_map_reduce,
    run_studio_sandbox_ab,
    update_session_graph,
    update_studio_judgment,
    verify_quotes,
    writeback_sandbox_counterexample,
)
from ..kdna_studio_vault import (
    MasterVaultManager,
    PrivateStagingBlockedError,
    session_disallows_disk_staging,
)
from ..memory.privacy import is_privacy_namespace
from ..secrets import state_dir as default_state_dir
from ..tools.kdna_library import KdnaLibrary


def _status_for_code(code: Optional[str]) -> int:
    if not code:
        return 400
    if code in ("KDNA_FORGE_PRIVACY_LOCAL_MODEL_REQUIRED", "KDNA_PRIVATE_STAGING_BLOCKED"):
        return 403
    if code == "KDNA_PRIVATE_STAGING_PLAINTEXT_EXISTS":
        return 409
    if code.endswith("_NOT_FOUND"):
        return 404
    if code.endswith("_FORBIDDEN") or code.endswith("_NOT_AUTHORIZED"):
        return 403
    if code.endswith("_COLLISION") or code.endswith("_CONFLICT"):
        return 409
    return 400


class _ForgePrivacyError(Exception):
    def __init__(self, code: str, detail: str) -> None:
        super().__init__(detail)
        self.code = code
        self.detail = detail


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def register_creation_studio_routes(
    app: FastAPI,
    manager: Any = None,
    *,
    library_provider: Optional[Callable[[], KdnaLibrary]] = None,
    state_dir_override: Optional[str | Path] = None,
    complete_provider: Optional[Callable[[], tuple[Any, str]]] = None,
    stream_complete_provider: Optional[Callable[[], tuple[Any, str]]] = None,
    fetch_tool: Optional[Callable[..., Any]] = None,
    search_tool: Optional[Callable[..., Any]] = None,
) -> None:
    """Attach Creation & Revision Studio REST endpoints onto ``app``."""

    _cache: dict[str, Any] = {}

    def _resolve_state_dir() -> Path:
        if state_dir_override is not None:
            return Path(state_dir_override).expanduser()
        manager_dir = getattr(manager, "data_dir", None)
        if manager_dir:
            return Path(manager_dir).expanduser()
        return default_state_dir()

    def _resolve_store() -> CreationStudioStore:
        root = _resolve_state_dir()
        cached = _cache.get("store")
        if cached is None or cached.state_dir != root:
            cached = CreationStudioStore(root)
            _cache["store"] = cached
        return cached

    def _resolve_library() -> KdnaLibrary:
        if callable(library_provider):
            return library_provider()
        if manager is not None and callable(getattr(manager, "kdna_library", None)):
            return manager.kdna_library()
        lib = _cache.get("library")
        if lib is None:
            lib = KdnaLibrary()
            _cache["library"] = lib
        return lib

    def _resolve_forge_config() -> Any:
        from ..config import ForgeConfig, forge_settings

        if manager is not None and callable(getattr(manager, "forge_config", None)):
            cfg = manager.forge_config()
            if cfg is not None:
                return cfg
        if manager is not None and hasattr(manager, "forge_model"):
            return ForgeConfig(
                forge_model=str(getattr(manager, "forge_model", "") or "").strip(),
                forge_privacy_lock=bool(getattr(manager, "forge_privacy_lock", True)),
            )
        return forge_settings()

    def _body_requests_private_forging(body: Optional[dict[str, Any]]) -> bool:
        if not isinstance(body, dict):
            return False
        if (
            body.get("private_forging") is True
            or body.get("privateForging") is True
            or body.get("private_input") is True
            or body.get("privateInput") is True
            or body.get("protected") is True
            or body.get("is_protected") is True
            or body.get("locked") is True
            or body.get("encrypted") is True
            or body.get("private") is True
            or body.get("requires_passphrase") is True
            or body.get("passphrase_protected") is True
            or body.get("allow_disk_staging") is False
            or bool(body.get("encryption"))
        ):
            return True
        if isinstance(body.get("voice"), dict) and (
            body["voice"].get("private") is True
            or body["voice"].get("private_forging") is True
            or body["voice"].get("privateForging") is True
        ):
            return True
        if _text(
            body.get("source_passphrase")
            or body.get("sourcePassphrase")
            or body.get("protect_password")
            or body.get("protectPassword")
            or body.get("passphrase")
        ):
            return True
        for key in ("asset_id", "assetId", "source_asset_id", "sourceAssetId", "namespace"):
            val = body.get(key)
            if isinstance(val, str) and is_privacy_namespace(val):
                return True
        return False

    def _form_to_privacy_body(form: Any) -> dict[str, Any]:
        """Extract normalized privacy/locked flags from multipart form-data fields."""
        truthy = {"1", "true", "yes", "on"}
        falsy = {"0", "false", "no", "off"}
        parsed: dict[str, Any] = {}
        for k in (
            "private_forging",
            "privateForging",
            "private_input",
            "privateInput",
            "protected",
            "is_protected",
            "locked",
            "encrypted",
            "private",
            "requires_passphrase",
            "passphrase_protected",
        ):
            val = form.get(k)
            if isinstance(val, str) and val.strip().lower() in truthy:
                parsed[k] = True
        ads_raw = form.get("allow_disk_staging")
        if isinstance(ads_raw, str) and ads_raw.strip().lower() in falsy:
            parsed["allow_disk_staging"] = False
        for k in ("source_passphrase", "sourcePassphrase", "protect_password", "protectPassword", "passphrase", "encryption"):
            val = form.get(k)
            if isinstance(val, str) and val.strip():
                parsed[k] = val.strip()
        for k in ("asset_id", "assetId", "source_asset_id", "sourceAssetId", "namespace"):
            val = form.get(k)
            if isinstance(val, str) and val.strip():
                parsed[k] = val.strip()
        return parsed

    def _latch_privacy_on_new_materials(
        result: dict[str, Any],
        body: dict[str, Any],
    ) -> None:
        if not (result.get("ok") and isinstance(result.get("session"), dict) and _body_requests_private_forging(body)):
            return
        sess_obj = result["session"]
        sess_obj["private_forging"] = True
        added_list = result.get("materials") if isinstance(result.get("materials"), list) else []
        added_ids = {
            str(m.get("material_id"))
            for m in added_list
            if isinstance(m, dict) and m.get("material_id")
        }
        if added_ids:
            for m in sess_obj.get("materials") or []:
                if isinstance(m, dict) and str(m.get("material_id")) in added_ids:
                    for flag in (
                        "protected",
                        "is_protected",
                        "locked",
                        "encrypted",
                        "private",
                        "requires_passphrase",
                        "passphrase_protected",
                    ):
                        if body.get(flag) is True:
                            m[flag] = True
                    if body.get("allow_disk_staging") is False:
                        m["allow_disk_staging"] = False
                    for id_key, target_key in (
                        ("asset_id", "asset_id"),
                        ("assetId", "asset_id"),
                        ("source_asset_id", "source_asset_id"),
                        ("sourceAssetId", "source_asset_id"),
                        ("namespace", "namespace"),
                    ):
                        val = body.get(id_key)
                        if isinstance(val, str) and is_privacy_namespace(val):
                            m[target_key] = val
        result["session"] = _resolve_store().save_session(sess_obj)

    def _is_private_forging_request(
        draft_id: str, body: Optional[dict[str, Any]] = None
    ) -> bool:
        store = _resolve_store()
        session = store.get_session(draft_id)
        if _body_requests_private_forging(body):
            # Latch privacy onto the persisted session so subsequent turns and
            # studio stages cannot exfiltrate earlier private transcripts to cloud
            # or stage plaintext files on disk.
            if isinstance(session, dict) and session.get("private_forging") is not True:
                session["private_forging"] = True
                store.save_session(session)
            return True
        if not isinstance(session, dict):
            return False
        return session_disallows_disk_staging(session)

    def _wrap_no_fallback(fn: Any, pinned_model: str) -> Any:
        import inspect

        sig = inspect.signature(fn)
        params = list(sig.parameters.values())
        accepts_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params)
        accepts_allow_fallback = accepts_kw or "allow_fallback" in sig.parameters
        pos_params = [
            p
            for p in params
            if p.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
        ]
        kw_only_names = {
            p.name for p in params if p.kind == inspect.Parameter.KEYWORD_ONLY
        }

        def _wrapped(model: str, messages: Any, tools: Any = None, **kwargs: Any) -> Any:
            target = pinned_model
            call_kwargs: dict[str, Any] = dict(kwargs)
            if accepts_allow_fallback:
                call_kwargs["allow_fallback"] = False
            elif not accepts_kw:
                call_kwargs = {k: v for k, v in call_kwargs.items() if k in sig.parameters}
            # Support keyword-only signatures (e.g. ProviderRouter.complete), 2-arg lambdas, and 3-arg callables.
            if not pos_params and ("model" in kw_only_names or accepts_kw):
                call_kwargs["model"] = target
                call_kwargs["messages"] = messages
                if "tools" in sig.parameters or accepts_kw:
                    call_kwargs["tools"] = tools
                return fn(**call_kwargs)
            if len(pos_params) == 2:
                return fn(target, messages, **call_kwargs)
            return fn(target, messages, tools, **call_kwargs)

        return _wrapped

    def _configured_complete(*, private_input: bool = False) -> tuple[Any, str]:
        if private_input:
            forge_cfg = _resolve_forge_config()
            if bool(getattr(forge_cfg, "forge_privacy_lock", True)):
                local_forge = str(getattr(forge_cfg, "forge_model", "") or "").strip()
                if not local_forge or not local_forge.startswith("ollama:"):
                    raise _ForgePrivacyError(
                        "KDNA_FORGE_PRIVACY_LOCAL_MODEL_REQUIRED",
                        "Private local forging requires a configured local Ollama forge_model "
                        "(ollama:*) while forge_privacy_lock is enabled; cloud egress is blocked.",
                    )
                if callable(complete_provider):
                    fn, _ = complete_provider()
                    if not callable(fn):
                        return None, ""
                    return _wrap_no_fallback(fn, local_forge), local_forge
                if manager is None or (
                    hasattr(manager, "provider") and getattr(manager, "provider", None) is None
                ):
                    return None, ""
                complete = getattr(manager, "provider_complete", None)
                if not callable(complete):
                    return None, ""
                return _wrap_no_fallback(complete, local_forge), local_forge
        if callable(complete_provider):
            return complete_provider()
        if manager is None:
            return None, ""
        if hasattr(manager, "provider") and getattr(manager, "provider", None) is None:
            return None, ""
        raw_model = getattr(manager, "model", "")
        model = raw_model.strip() if isinstance(raw_model, str) else ""
        complete = getattr(manager, "provider_complete", None)
        if not model or not callable(complete):
            return None, ""
        return complete, model

    def _configured_stream_complete(*, private_input: bool = False) -> Any:
        if private_input:
            forge_cfg = _resolve_forge_config()
            if bool(getattr(forge_cfg, "forge_privacy_lock", True)):
                local_forge = str(getattr(forge_cfg, "forge_model", "") or "").strip()
                if not local_forge or not local_forge.startswith("ollama:"):
                    raise _ForgePrivacyError(
                        "KDNA_FORGE_PRIVACY_LOCAL_MODEL_REQUIRED",
                        "Private local forging requires a configured local Ollama forge_model "
                        "(ollama:*) while forge_privacy_lock is enabled; cloud egress is blocked.",
                    )
                if callable(stream_complete_provider):
                    stream_fn, _ = stream_complete_provider()
                    return _wrap_no_fallback(stream_fn, local_forge) if callable(stream_fn) else None
                if callable(complete_provider):
                    return None
                if manager is None or (
                    hasattr(manager, "provider") and getattr(manager, "provider", None) is None
                ):
                    return None
                stream_fn = getattr(manager, "provider_stream", None)
                return _wrap_no_fallback(stream_fn, local_forge) if callable(stream_fn) else None
        if callable(stream_complete_provider):
            stream_fn, _ = stream_complete_provider()
            return stream_fn
        if callable(complete_provider):
            # Tests passing explicit complete_provider don't expect implicit manager streaming.
            return None
        if manager is None:
            return None
        if hasattr(manager, "provider") and getattr(manager, "provider", None) is None:
            return None
        stream_fn = getattr(manager, "provider_stream", None)
        return stream_fn if callable(stream_fn) else None

    def _emit_ws_event(event_type: str, data: dict[str, Any]) -> None:
        """Thread-safe fire-and-forget Studio event push over ``/ws/events``."""
        if manager is None:
            return
        broadcast = getattr(manager, "broadcast_event", None)
        if not callable(broadcast):
            return
        payload = {"type": event_type, "data": dict(data)}
        loop = getattr(manager, "_event_loop", None)
        if loop is not None and not loop.is_closed():
            try:
                loop.call_soon_threadsafe(lambda: loop.create_task(broadcast(payload)))
                return
            except RuntimeError:
                pass
        try:
            running = asyncio.get_running_loop()
            running.create_task(broadcast(payload))
        except RuntimeError:
            pass

    def _notify_library_changed(detail: dict[str, Any]) -> None:
        if manager is not None and callable(getattr(manager, "notify_library_changed", None)):
            try:
                manager.notify_library_changed(detail)
            except Exception:  # noqa: BLE001
                pass

    def _load_work_conversation(session_id: str) -> Optional[dict[str, str]]:
        if manager is None:
            return None
        store = getattr(manager, "session_store", None) or getattr(manager, "store", None)
        loaded_record = None
        if store is not None and callable(getattr(store, "load", None)):
            try:
                loaded_record = store.load(session_id)
            except Exception:  # noqa: BLE001
                loaded_record = None
        engines = getattr(manager, "_engines", None)
        if isinstance(engines, dict) and session_id in engines:
            engine = engines.get(session_id)
            live_msgs = getattr(engine, "messages", None)
            if isinstance(live_msgs, list) and live_msgs:
                title = (
                    getattr(loaded_record, "title", None)
                    or (loaded_record.get("title") if isinstance(loaded_record, dict) else None)
                    or f"Work session {session_id}"
                )
                live = format_work_session_transcript(
                    {"session_id": session_id, "title": title, "messages": live_msgs}
                )
                if live is not None:
                    return live
        if loaded_record is not None:
            return format_work_session_transcript(loaded_record)
        return None

    def _result_response(result: dict[str, Any]) -> Any:
        if result.get("ok") is True:
            return result
        return JSONResponse(result, status_code=_status_for_code(result.get("code")))

    def _broadcast_draft_updated(session: dict[str, Any]) -> None:
        judgments = session.get("judgments") or []
        adopted_count = sum(1 for j in judgments if isinstance(j, dict) and j.get("adoption") in ("personal", "research"))
        _emit_ws_event(
            "studio_draft_updated",
            {
                "draft_id": session.get("draft_id"),
                "updated_at": session.get("updated_at"),
                "judgment_count": len(judgments),
                "adopted_count": adopted_count,
                "title": session.get("title") or "",
            },
        )

    # ------------------------------------------------------------------ #
    # Sessions CRUD
    # ------------------------------------------------------------------ #

    @app.get("/v1/kdna/studio/sessions")
    def studio_list_sessions() -> dict[str, Any]:
        return {"ok": True, "sessions": _resolve_store().list_sessions()}

    @app.post("/v1/kdna/studio/sessions")
    def studio_create_session(body: Optional[dict[str, Any]] = None) -> Any:
        body = body or {}
        starting_path = str(body.get("starting_path") or body.get("startingPath") or "interview")
        epistemic_mode = body.get("epistemic_mode") or body.get("epistemicMode")
        domain = body.get("domain") or body.get("domainName")
        opening_text = body.get("opening_text") or body.get("openingText")
        source_asset_id = body.get("source_asset_id") or body.get("sourceAssetId")
        source_asset_version = body.get("source_asset_version") or body.get("sourceAssetVersion")
        revision_mode = str(body.get("revision_mode") or body.get("revisionMode") or "revise")
        source_passphrase = body.get("source_passphrase") or body.get("sourcePassphrase")
        note_items = body.get("note_items") if body.get("note_items") is not None else body.get("noteItems")
        session_ids = body.get("session_ids") if body.get("session_ids") is not None else body.get("sessionIds")

        result = create_studio_session(
            _resolve_store(),
            starting_path=starting_path,
            epistemic_mode=epistemic_mode,
            title=body.get("title"),
            summary=body.get("summary"),
            domain=domain,
            language=str(body.get("language") or "zh"),
            creator=body.get("creator"),
            opening_text=opening_text,
            source_asset_id=source_asset_id,
            source_asset_version=source_asset_version,
            revision_mode=revision_mode,
            source_passphrase=source_passphrase,
            note_items=note_items if isinstance(note_items, list) else None,
            session_ids=session_ids if isinstance(session_ids, list) else None,
            conversation_loader=_load_work_conversation,
            library=_resolve_library(),
            private_forging=_body_requests_private_forging(body),
        )
        if result.get("ok") and isinstance(result.get("session"), dict):
            _broadcast_draft_updated(result["session"])
        return _result_response(result)

    @app.get("/v1/kdna/studio/sessions/{draft_id}")
    def studio_get_session(draft_id: str) -> Any:
        session = _resolve_store().get_session(draft_id)
        if session is None:
            return JSONResponse(
                {"ok": False, "code": "KDNA_STUDIO_SESSION_NOT_FOUND", "error": f"session '{draft_id}' not found"},
                status_code=404,
            )
        return {"ok": True, "session": session}

    @app.patch("/v1/kdna/studio/sessions/{draft_id}")
    def studio_patch_session(draft_id: str, body: dict[str, Any]) -> Any:
        body = body or {}
        store = _resolve_store()
        session = store.get_session(draft_id)
        if session is None:
            return JSONResponse(
                {"ok": False, "code": "KDNA_STUDIO_SESSION_NOT_FOUND", "error": f"session '{draft_id}' not found"},
                status_code=404,
            )
        if "epistemic_mode" in body and body["epistemic_mode"] is not None:
            mode = _text(body["epistemic_mode"])
            if mode not in EPISTEMIC_MODES:
                return JSONResponse(
                    {
                        "ok": False,
                        "code": "KDNA_STUDIO_INVALID_MODE",
                        "error": f"epistemic_mode must be one of {EPISTEMIC_MODES}",
                    },
                    status_code=400,
                )
            session["epistemic_mode"] = mode
        for key in ("title", "summary", "domain", "language"):
            if key in body and body[key] is not None:
                session[key] = _text(body[key])
        for list_key in ("keywords", "worldview", "value_order"):
            if list_key in body and isinstance(body[list_key], list):
                session[list_key] = [str(x).strip() for x in body[list_key] if isinstance(x, str) and x.strip()]
        if "creator" in body and body["creator"] is not None:
            raw_c = body["creator"]
            if isinstance(raw_c, str) and raw_c.strip():
                session["creator"] = {"id": "author", "name": raw_c.strip()[:120], "kind": "person"}
            elif isinstance(raw_c, dict):
                session["creator"] = {
                    "id": _text(raw_c.get("id")) or "author",
                    "name": _text(raw_c.get("name")) or (session.get("creator") or {}).get("name") or "Author",
                    "kind": _text(raw_c.get("kind")) or "person",
                }
        if "revision_mode" in body and isinstance(session.get("source_asset"), dict):
            rm = _text(body["revision_mode"])
            if rm in ("revise", "derive"):
                session["source_asset"]["mode"] = rm
                if rm == "derive":
                    for j in session.get("judgments") or []:
                        if isinstance(j, dict):
                            j["untouched_from_source"] = False
        if _body_requests_private_forging(body):
            session["private_forging"] = True
        saved = store.save_session(session)
        _broadcast_draft_updated(saved)
        return {"ok": True, "session": saved}

    @app.delete("/v1/kdna/studio/sessions/{draft_id}")
    def studio_delete_session(draft_id: str) -> Any:
        deleted = _resolve_store().delete_session(draft_id)
        if not deleted:
            return JSONResponse(
                {"ok": False, "code": "KDNA_STUDIO_SESSION_NOT_FOUND", "error": f"session '{draft_id}' not found"},
                status_code=404,
            )
        return {"ok": True, "deleted": True, "draft_id": draft_id}

    # ------------------------------------------------------------------ #
    # Multi-Format Material Ingestion (JSON OR Multipart)
    # ------------------------------------------------------------------ #

    @app.post("/v1/kdna/studio/sessions/{draft_id}/materials")
    async def studio_add_materials(draft_id: str, request: Request) -> Any:
        content_type = (request.headers.get("content-type") or "").lower()
        secrets = getattr(manager, "secrets", None) if manager is not None else None

        if "multipart/form-data" in content_type:
            form = await request.form()
            ownership = _text(form.get("ownership")) or None
            origin = _text(form.get("origin")) or "file"
            title = _text(form.get("title")) or None
            uploaded: list[tuple[str, bytes]] = []
            for field_name in ("file", "files"):
                for item in form.getlist(field_name):
                    if hasattr(item, "read"):
                        fname = getattr(item, "filename", None) or "upload.txt"
                        raw = await item.read()
                        uploaded.append((str(fname), bytes(raw)))
            pasted = _text(form.get("text") or form.get("content")) or None
            result = await asyncio.to_thread(
                ingest_material,
                _resolve_store(),
                draft_id,
                ownership=ownership,
                origin=origin,
                title=title,
                text=pasted,
                uploaded_files=uploaded or None,
                fetch_tool=fetch_tool,
                secrets=secrets,
            )
            _latch_privacy_on_new_materials(result, _form_to_privacy_body(form))
        else:
            try:
                body = await request.json()
            except Exception:  # noqa: BLE001
                body = {}
            if not isinstance(body, dict):
                body = {}
            urls = body.get("urls")
            if urls is None and _text(body.get("url")):
                urls = [_text(body.get("url"))]
            notes_payload = body.get("notes") if body.get("notes") is not None else body.get("note_items")
            if notes_payload is None:
                notes_payload = body.get("noteItems")
            local_paths = body.get("local_paths")
            if local_paths is None and _text(body.get("path")):
                local_paths = [_text(body.get("path"))]
            raw_origin = _text(body.get("origin")) or None
            if raw_origin == "notes":
                raw_origin = "record"
            elif raw_origin == "local_paths":
                raw_origin = "file"
            result = await asyncio.to_thread(
                ingest_material,
                _resolve_store(),
                draft_id,
                ownership=_text(body.get("ownership")) or None,
                origin=raw_origin,
                title=_text(body.get("title")) or None,
                text=body.get("text") if isinstance(body.get("text"), str) else body.get("content"),
                local_paths=local_paths if isinstance(local_paths, list) else None,
                obsidian=body.get("obsidian") if isinstance(body.get("obsidian"), dict) else None,
                feishu=body.get("feishu") if isinstance(body.get("feishu"), dict) else None,
                notes=notes_payload if isinstance(notes_payload, list) else None,
                urls=urls if isinstance(urls, list) else None,
                fetch_tool=fetch_tool,
                secrets=secrets,
            )
            _latch_privacy_on_new_materials(result, body)

        if result.get("ok") and isinstance(result.get("session"), dict):
            _broadcast_draft_updated(result["session"])
        return _result_response(result)

    @app.delete("/v1/kdna/studio/sessions/{draft_id}/materials/{material_id}")
    def studio_delete_material(draft_id: str, material_id: str) -> Any:
        result = delete_material(_resolve_store(), draft_id, material_id)
        if result.get("ok") and isinstance(result.get("session"), dict):
            _broadcast_draft_updated(result["session"])
        return _result_response(result)

    # ------------------------------------------------------------------ #
    # Research Authorization Gate (K05 Scope-Only)
    # ------------------------------------------------------------------ #

    @app.post("/v1/kdna/studio/sessions/{draft_id}/authorize-research")
    def studio_authorize_research(draft_id: str, body: dict[str, Any]) -> Any:
        body = body or {}
        secrets = getattr(manager, "secrets", None) if manager is not None else None
        result = authorize_research(
            _resolve_store(),
            draft_id,
            approved=body.get("approved") is True,
            scope_summary=str(body.get("scope_summary") or ""),
            urls=body.get("urls") if isinstance(body.get("urls"), list) else None,
            queries=body.get("queries") if isinstance(body.get("queries"), list) else None,
            fetch_now=bool(body.get("fetch_now", True)),
            fetch_tool=fetch_tool,
            search_tool=search_tool,
            secrets=secrets,
        )
        if result.get("ok") and isinstance(result.get("session"), dict):
            _broadcast_draft_updated(result["session"])
        return _result_response(result)

    # ------------------------------------------------------------------ #
    # Bounded 4-Tool CreationAgent Turn (True Async SSE + WS streaming)
    # ------------------------------------------------------------------ #

    @app.post("/v1/kdna/studio/sessions/{draft_id}/turn")
    async def studio_turn(draft_id: str, request: Request) -> Any:
        try:
            raw_body = await request.body()
            body = json.loads(raw_body.decode("utf-8")) if raw_body.strip() else {}
        except Exception:  # noqa: BLE001
            body = {}
        if not isinstance(body, dict):
            body = {}

        is_private = _is_private_forging_request(draft_id, body)
        try:
            complete, model = _configured_complete(private_input=is_private)
            stream_complete = _configured_stream_complete(private_input=is_private)
        except _ForgePrivacyError as exc:
            return JSONResponse({"ok": False, "code": exc.code, "error": exc.detail}, status_code=403)
        secrets = getattr(manager, "secrets", None) if manager is not None else None
        accept = (request.headers.get("accept") or "").lower()
        wants_sse = (
            "text/event-stream" in accept
            or request.query_params.get("stream") in ("1", "true", "yes")
            or body.get("stream") is True
        )

        voice_arg = body.get("voice") if isinstance(body.get("voice"), dict) else None
        answer_card = body.get("answer_card") if isinstance(body.get("answer_card"), dict) else None
        focused_jid = body.get("focused_judgment_id") or body.get("focusedJudgmentId")
        message_arg = body.get("message")
        retry_last_user = bool(
            body.get("retry_last_user_turn") is True or body.get("retryLastUserTurn") is True
        )

        if not wants_sse:
            agent = CreationAgent(
                _resolve_store(),
                complete=complete,
                stream_complete=stream_complete,
                model=model,
                emit_event=_emit_ws_event,
                fetch_tool=fetch_tool,
                search_tool=search_tool,
                secrets=secrets,
            )
            result = await asyncio.to_thread(
                agent.run_turn,
                draft_id,
                message=message_arg,
                answer_card=answer_card,
                focused_judgment_id=focused_jid,
                voice=voice_arg,
                retry_last_user_turn=retry_last_user,
            )
            if result.get("ok") is False and result.get("code") == "KDNA_STUDIO_SESSION_NOT_FOUND":
                return JSONResponse(result, status_code=404)
            return result

        # Check existence before opening the SSE stream so missing sessions return clean 404.
        store = _resolve_store()
        if store.get_session(draft_id) is None:
            return JSONResponse(
                {"ok": False, "code": "KDNA_STUDIO_SESSION_NOT_FOUND", "error": f"session '{draft_id}' not found"},
                status_code=404,
            )

        loop = asyncio.get_running_loop()
        queue: asyncio.Queue[Optional[tuple[str, dict[str, Any]]]] = asyncio.Queue()

        def _emit_both(event_type: str, data: dict[str, Any]) -> None:
            _emit_ws_event(event_type, data)
            try:
                loop.call_soon_threadsafe(queue.put_nowait, (event_type, dict(data)))
            except RuntimeError:
                pass

        agent = CreationAgent(
            store,
            complete=complete,
            stream_complete=stream_complete,
            model=model,
            emit_event=_emit_both,
            fetch_tool=fetch_tool,
            search_tool=search_tool,
            secrets=secrets,
        )

        async def _run_and_signal() -> None:
            try:
                result = await asyncio.to_thread(
                    agent.run_turn,
                    draft_id,
                    message=message_arg,
                    answer_card=answer_card,
                    focused_judgment_id=focused_jid,
                    voice=voice_arg,
                    retry_last_user_turn=retry_last_user,
                )
                event_name = "studio_turn_done" if result.get("ok") else "studio_turn_error"
                await queue.put((event_name, result))
            except Exception as exc:  # noqa: BLE001
                await queue.put((
                    "studio_turn_error",
                    {
                        "ok": False,
                        "code": "studio_turn_internal_error",
                        "error": str(exc),
                        "session": store.get_session(draft_id),
                    },
                ))
            finally:
                await queue.put(None)

        async def _sse_generator():
            task = asyncio.create_task(_run_and_signal())
            try:
                while True:
                    item = await queue.get()
                    if item is None:
                        break
                    ev_type, ev_data = item
                    encoded = json.dumps(ev_data, ensure_ascii=False)
                    yield f"event: {ev_type}\ndata: {encoded}\n\n"
            finally:
                if not task.done():
                    task.cancel()

        return StreamingResponse(
            _sse_generator(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )

    # ------------------------------------------------------------------ #
    # Local Offline Voice Audio Persistence & Raw-Transcript Restore
    # (100% local loopback only; zero cloud audio upload)
    # ------------------------------------------------------------------ #

    @app.post("/v1/kdna/studio/sessions/{draft_id}/audio")
    async def studio_save_audio(draft_id: str, request: Request) -> Any:
        content_type = (request.headers.get("content-type") or "").lower()
        store = _resolve_store()
        if "multipart/form-data" in content_type:
            form = await request.form()
            file_item = form.get("file")
            if not hasattr(file_item, "read"):
                return JSONResponse(
                    {"ok": False, "code": "KDNA_STUDIO_AUDIO_EMPTY", "error": "missing audio file"},
                    status_code=400,
                )
            raw_bytes = bytes(await file_item.read())
            fname = str(getattr(file_item, "filename", None) or "clip.m4a")
            ext = Path(fname).suffix.lstrip(".") or _text(form.get("ext")) or "m4a"
            try:
                duration_ms = int(float(_text(form.get("duration_ms")) or "0"))
            except ValueError:
                duration_ms = 0
            audio_private = _body_requests_private_forging(_form_to_privacy_body(form))
        else:
            try:
                body = await request.json()
            except Exception:  # noqa: BLE001
                body = {}
            if not isinstance(body, dict):
                body = {}
            b64 = _text(body.get("audio_b64") or body.get("audioBase64"))
            if not b64:
                return JSONResponse(
                    {"ok": False, "code": "KDNA_STUDIO_AUDIO_EMPTY", "error": "audio_b64 is required"},
                    status_code=400,
                )
            try:
                raw_bytes = base64.b64decode(b64)
            except Exception:  # noqa: BLE001
                return JSONResponse(
                    {"ok": False, "code": "KDNA_STUDIO_AUDIO_INVALID", "error": "invalid base64 audio payload"},
                    status_code=400,
                )
            ext = _text(body.get("ext") or body.get("format")) or "m4a"
            try:
                duration_ms = int(float(body.get("duration_ms") or body.get("durationMs") or 0))
            except (TypeError, ValueError):
                duration_ms = 0
            audio_private = _body_requests_private_forging(body)

        res = store.save_audio(
            draft_id,
            raw_bytes,
            ext=ext,
            duration_ms=duration_ms,
            private_forging=audio_private,
        )
        return _result_response(res)

    @app.api_route("/v1/kdna/studio/sessions/{draft_id}/audio/{audio_id}", methods=["GET", "HEAD"])
    def studio_get_audio(draft_id: str, audio_id: str) -> Any:
        store = _resolve_store()
        ephemeral = store.read_ephemeral_audio(draft_id, audio_id)
        if ephemeral is not None:
            raw_bytes, mime = ephemeral
            return Response(
                content=raw_bytes,
                media_type=mime,
                headers={
                    "Cache-Control": "private, no-store",
                    "Content-Disposition": f'inline; filename="{audio_id}"',
                },
            )
        resolved = store.resolve_audio_path(draft_id, audio_id)
        if resolved is None:
            return JSONResponse(
                {"ok": False, "code": "KDNA_STUDIO_AUDIO_NOT_FOUND", "error": f"audio '{audio_id}' not found"},
                status_code=404,
            )
        path, mime = resolved
        return FileResponse(
            str(path),
            media_type=mime,
            filename=path.name,
            headers={"Cache-Control": "private, no-store"},
        )

    @app.post("/v1/kdna/studio/sessions/{draft_id}/messages/{message_id}/restore-raw")
    def studio_restore_message_raw(draft_id: str, message_id: str, body: Optional[dict[str, Any]] = None) -> Any:
        body = body or {}
        restore_flag = bool(body.get("restore", True))
        res = restore_message_raw_text(_resolve_store(), draft_id, message_id, restore=restore_flag)
        if res.get("ok") and isinstance(res.get("session"), dict):
            _broadcast_draft_updated(res["session"])
        return _result_response(res)

    # ------------------------------------------------------------------ #
    # Judgment Cards Review / Edit / Manual Add / Remove
    # ------------------------------------------------------------------ #

    @app.post("/v1/kdna/studio/sessions/{draft_id}/judgments")
    def studio_add_judgment(draft_id: str, body: dict[str, Any]) -> Any:
        body = body or {}
        store = _resolve_store()
        session = store.get_session(draft_id)
        if session is None:
            return JSONResponse(
                {"ok": False, "code": "KDNA_STUDIO_SESSION_NOT_FOUND", "error": f"session '{draft_id}' not found"},
                status_code=404,
            )
        focus = _text(body.get("focus") or body.get("question"))
        statement = _text(body.get("statement") or body.get("judgment"))
        if not focus or not statement:
            return JSONResponse(
                {"ok": False, "code": "KDNA_STUDIO_JUDGMENT_FIELDS_REQUIRED", "error": "focus and statement are required"},
                status_code=400,
            )
        existing_ids = {str(j.get("id")) for j in (session.get("judgments") or []) if isinstance(j, dict)}
        jid = _text(body.get("id")) or f"j:{len(existing_ids) + 1}"
        while jid in existing_ids:
            jid = f"j:{uuid.uuid4().hex[:6]}"
        form = _text(body.get("form")) or "conclusion"
        if form not in ("conclusion", "rule"):
            form = "conclusion"
        ak = _text(body.get("answer_kind")) or ("guidance" if form == "rule" else "preference")
        if ak not in DRAFT_ANSWER_KINDS:
            ak = "other"
        adoption = _text(body.get("adoption")) or "personal"
        if adoption not in ADOPTION_STATES:
            adoption = "pending"
        quotes, qv = verify_quotes(body.get("quotes") or [], session)
        judgment = {
            "id": jid,
            "focus": focus,
            "statement": statement,
            "form": form,
            "answer_kind": ak,
            "method": body.get("method") or "other",
            "reasons": [str(x).strip() for x in (body.get("reasons") or []) if isinstance(x, str) and x.strip()],
            "applies_when": _text(body.get("applies_when") or body.get("conditions")) or session.get("summary") or focus,
            "boundaries": _text(body.get("boundaries")),
            "exceptions": _normalize_exceptions_arg(body.get("exceptions")),
            "misuse": [str(x).strip() for x in (body.get("misuse") or []) if isinstance(x, str) and x.strip()],
            "source_refs": [str(x).strip() for x in (body.get("source_refs") or []) if isinstance(x, str) and x.strip()],
            "quotes": quotes,
            "quote_verified": qv,
            "adoption": adoption,
            "origin": "user_edited",
            "untouched_from_source": False,
        }
        session.setdefault("judgments", []).append(judgment)
        saved = store.save_session(session)
        _broadcast_draft_updated(saved)
        return {"ok": True, "judgment": judgment, "session": saved}

    @app.patch("/v1/kdna/studio/sessions/{draft_id}/judgments/{judgment_id}")
    def studio_patch_judgment(draft_id: str, judgment_id: str, body: dict[str, Any]) -> Any:
        result = update_studio_judgment(_resolve_store(), draft_id, judgment_id, body or {})
        if result.get("ok") and isinstance(result.get("session"), dict):
            _broadcast_draft_updated(result["session"])
        return _result_response(result)

    @app.delete("/v1/kdna/studio/sessions/{draft_id}/judgments/{judgment_id}")
    def studio_delete_judgment(draft_id: str, judgment_id: str) -> Any:
        store = _resolve_store()
        session = store.get_session(draft_id)
        if session is None:
            return JSONResponse(
                {"ok": False, "code": "KDNA_STUDIO_SESSION_NOT_FOUND", "error": f"session '{draft_id}' not found"},
                status_code=404,
            )
        before = len(session.get("judgments") or [])
        session["judgments"] = [j for j in (session.get("judgments") or []) if j.get("id") != judgment_id]
        if len(session["judgments"]) == before:
            return JSONResponse(
                {"ok": False, "code": "KDNA_STUDIO_JUDGMENT_NOT_FOUND", "error": f"judgment '{judgment_id}' not found"},
                status_code=404,
            )
        saved = store.save_session(session)
        _broadcast_draft_updated(saved)
        return {"ok": True, "deleted": True, "judgment_id": judgment_id, "session": saved}

    # ------------------------------------------------------------------ #
    # Live Container 0.6.0 Preview & Publish
    # ------------------------------------------------------------------ #

    @app.post("/v1/kdna/studio/sessions/{draft_id}/preview-kdna")
    async def studio_preview_kdna(
        draft_id: str,
        request: Request,
        raw: bool = False,
    ) -> Any:
        body: dict[str, Any] = {}
        try:
            raw_body = await request.body()
            if raw_body.strip():
                parsed = json.loads(raw_body.decode("utf-8"))
                if isinstance(parsed, dict):
                    body = parsed
        except Exception:  # noqa: BLE001
            body = {}
        result = await asyncio.to_thread(
            compile_preview_kdna,
            _resolve_store(),
            draft_id,
            library=_resolve_library(),
            source_passphrase=body.get("source_passphrase") or body.get("sourcePassphrase"),
        )
        if not result.get("ok"):
            safe = {k: v for k, v in result.items() if k != "bytes"}
            return JSONResponse(safe, status_code=_status_for_code(result.get("code")))

        accept = (request.headers.get("accept") or "").lower()
        if raw or "application/octet-stream" in accept:
            return Response(
                content=result["bytes"],
                media_type="application/octet-stream",
                headers={
                    "Content-Disposition": f'inline; filename="{result["filename"]}"',
                    "X-KDNA-Asset-Id": str(result.get("asset_id") or ""),
                    "X-KDNA-Asset-Version": str(result.get("version") or ""),
                    "X-KDNA-Sha256": str(result.get("sha256") or ""),
                },
            )
        payload = {k: v for k, v in result.items() if k != "bytes"}
        return payload

    @app.post("/v1/kdna/studio/sessions/{draft_id}/publish")
    def studio_publish(draft_id: str, body: Optional[dict[str, Any]] = None) -> Any:
        body = body or {}
        store = _resolve_store()
        if _body_requests_private_forging(body) or any(body.get(k) for k in ("title", "domain", "summary")):
            sess = store.get_session(draft_id)
            if sess is not None:
                if _text(body.get("title")):
                    sess["title"] = _text(body.get("title"))
                if _text(body.get("domain")):
                    sess["domain"] = _text(body.get("domain"))
                if _text(body.get("summary")):
                    sess["summary"] = _text(body.get("summary"))
                if _body_requests_private_forging(body):
                    sess["private_forging"] = True
                store.save_session(sess)
        withdrawn_ids = body.get("withdrawn_judgment_ids")
        if withdrawn_ids is None:
            withdrawn_ids = body.get("withdrawnJudgmentIds")
        replacement_limits = body.get("replacement_limits")
        if replacement_limits is None:
            replacement_limits = body.get("replacementLimits")
        try:
            result = publish_session(
                store,
                draft_id,
                library=_resolve_library(),
                protect_password=body.get("protect_password") or body.get("protectPassword"),
                confirm_diff=bool(body.get("confirm_diff", body.get("confirmDiff", False))),
                source_passphrase=body.get("source_passphrase") or body.get("sourcePassphrase"),
                revision_note=body.get("revision_note") or body.get("revisionNote") or body.get("note"),
                version_override=_text(body.get("version")) or None,
                withdrawn_judgment_ids=withdrawn_ids if isinstance(withdrawn_ids, list) else None,
                replacement_limits=replacement_limits if isinstance(replacement_limits, dict) else None,
                on_library_changed=_notify_library_changed,
            )
        except PrivateStagingBlockedError as exc:
            return JSONResponse(
                {"ok": False, "code": exc.code, "error": str(exc)},
                status_code=_status_for_code(exc.code),
            )
        if result.get("ok") and isinstance(result.get("session"), dict):
            _broadcast_draft_updated(result["session"])
        return _result_response(result)

    # ------------------------------------------------------------------ #
    # Distill From Completed Work Sessions -> Studio Session
    # ------------------------------------------------------------------ #

    @app.post("/v1/kdna/create/from-sessions")
    def studio_create_from_sessions(body: dict[str, Any]) -> Any:
        body = body or {}
        raw_ids = body.get("session_ids") if body.get("session_ids") is not None else body.get("sessionIds")
        session_ids = [_text(s) for s in (raw_ids or []) if _text(s)]
        if not session_ids:
            return JSONResponse(
                {
                    "ok": False,
                    "code": "KDNA_STUDIO_SESSION_IDS_REQUIRED",
                    "error": "session_ids must be a non-empty list of completed Work session ids",
                },
                status_code=400,
            )

        # Allow inline transcripts fallback for callers/tests without a full ConversationStore.
        inline_records = body.get("records") if isinstance(body.get("records"), dict) else {}

        def _loader(sid: str) -> Optional[dict[str, str]]:
            loaded = _load_work_conversation(sid)
            if loaded is not None:
                return loaded
            if sid in inline_records:
                return format_work_session_transcript(inline_records[sid])
            return None

        result = create_studio_session(
            _resolve_store(),
            starting_path="work_records",
            epistemic_mode="works",
            title=body.get("title"),
            summary=body.get("summary"),
            domain=body.get("domain") or body.get("domainName"),
            language=str(body.get("language") or "zh"),
            session_ids=session_ids,
            conversation_loader=_loader,
            library=_resolve_library(),
            private_forging=_body_requests_private_forging(body),
        )
        if not result.get("ok"):
            return _result_response(result)
        session = result["session"]
        imported = sum(1 for m in (session.get("materials") or []) if m.get("origin") == "work_session")
        _broadcast_draft_updated(session)
        return {
            "ok": True,
            "session": session,
            "imported_sessions": imported,
        }

    # ------------------------------------------------------------------ #
    # M2: Git/PR/ADR & Feedback Ingest, Map-Reduce, Stage A/B, Master Vault
    # ------------------------------------------------------------------ #

    @app.post("/v1/kdna/studio/sessions/{draft_id}/materials/git")
    async def studio_ingest_git(draft_id: str, body: dict[str, Any]) -> Any:
        body = body or {}
        repo_path = _text(body.get("repo_path") or body.get("repoPath"))
        if not repo_path:
            return JSONResponse(
                {"ok": False, "code": "KDNA_GIT_REPO_REQUIRED", "error": "repo_path is required"},
                status_code=400,
            )
        result = await asyncio.to_thread(
            ingest_git_materials,
            _resolve_store(),
            draft_id,
            repo_path,
            include_commits=bool(body.get("include_commits", body.get("includeCommits", True))),
            include_prs=bool(body.get("include_prs", body.get("includePrs", True))),
            include_adrs=bool(body.get("include_adrs", body.get("includeAdrs", True))),
            max_commits=int(body.get("max_commits") or body.get("maxCommits") or 40),
        )
        _latch_privacy_on_new_materials(result, body)
        if result.get("ok") and isinstance(result.get("session"), dict):
            _broadcast_draft_updated(result["session"])
        return _result_response(result)

    @app.post("/v1/kdna/studio/sessions/{draft_id}/materials/feedback")
    async def studio_ingest_feedback(draft_id: str, body: Optional[dict[str, Any]] = None) -> Any:
        body = body or {}
        raw_pids = body.get("proposal_ids") if body.get("proposal_ids") is not None else body.get("proposalIds")
        result = await asyncio.to_thread(
            ingest_feedback_materials,
            _resolve_store(),
            draft_id,
            proposal_ids=raw_pids if isinstance(raw_pids, list) else None,
            asset_id=_text(body.get("asset_id") or body.get("assetId")) or None,
        )
        _latch_privacy_on_new_materials(result, body)
        if result.get("ok") and isinstance(result.get("session"), dict):
            _broadcast_draft_updated(result["session"])
        return _result_response(result)

    @app.post("/v1/kdna/studio/sessions/{draft_id}/map-reduce")
    async def studio_map_reduce(draft_id: str, body: Optional[dict[str, Any]] = None) -> Any:
        body = body or {}
        try:
            complete, model = _configured_complete(
                private_input=_is_private_forging_request(draft_id, body)
            )
        except _ForgePrivacyError as exc:
            return JSONResponse({"ok": False, "code": exc.code, "error": exc.detail}, status_code=403)
        try:
            result = await asyncio.to_thread(
                run_studio_map_reduce,
                _resolve_store(),
                draft_id,
                complete=complete,
                model=model,
                force=bool(body.get("force", False)),
            )
        except PrivateStagingBlockedError as exc:
            return JSONResponse(
                {"ok": False, "code": exc.code, "error": str(exc)},
                status_code=_status_for_code(exc.code),
            )
        if result.get("ok") and isinstance(result.get("session"), dict):
            _broadcast_draft_updated(result["session"])
        return _result_response(result)

    @app.post("/v1/kdna/studio/sessions/{draft_id}/stage-a/generate")
    async def studio_stage_a_generate(draft_id: str, body: Optional[dict[str, Any]] = None) -> Any:
        body = body or {}
        try:
            complete, model = _configured_complete(
                private_input=_is_private_forging_request(draft_id, body)
            )
        except _ForgePrivacyError as exc:
            return JSONResponse({"ok": False, "code": exc.code, "error": exc.detail}, status_code=403)
        try:
            result = await asyncio.to_thread(
                generate_stage_a,
                _resolve_store(),
                draft_id,
                complete=complete,
                model=model,
                force_map_reduce=bool(body.get("force_map_reduce", body.get("forceMapReduce", False))),
            )
        except PrivateStagingBlockedError as exc:
            return JSONResponse(
                {"ok": False, "code": exc.code, "error": str(exc)},
                status_code=_status_for_code(exc.code),
            )
        if result.get("ok") and isinstance(result.get("session"), dict):
            _broadcast_draft_updated(result["session"])
        return _result_response(result)

    @app.patch("/v1/kdna/studio/sessions/{draft_id}/stage-a")
    def studio_stage_a_patch(draft_id: str, body: dict[str, Any]) -> Any:
        body = body or {}
        result = patch_stage_a(
            _resolve_store(),
            draft_id,
            topics=body.get("topics") if isinstance(body.get("topics"), list) else None,
            delete_topic_ids=body.get("delete_topic_ids") if isinstance(body.get("delete_topic_ids"), list) else None,
            merge_topic_ids=body.get("merge_topic_ids") if isinstance(body.get("merge_topic_ids"), list) else None,
            merged_focus=body.get("merged_focus") if isinstance(body.get("merged_focus"), str) else None,
            merged_stance=body.get("merged_stance") if isinstance(body.get("merged_stance"), str) else None,
            selected_tier=body.get("selected_tier") if body.get("selected_tier") in (1, 2, 3) else None,
            highest_question=body.get("highest_question") if isinstance(body.get("highest_question"), str) else None,
            asset_boundaries=body.get("asset_boundaries") if isinstance(body.get("asset_boundaries"), str) else None,
        )
        if result.get("ok") and isinstance(result.get("session"), dict):
            _broadcast_draft_updated(result["session"])
        return _result_response(result)

    @app.post("/v1/kdna/studio/sessions/{draft_id}/stage-a/lock")
    async def studio_stage_a_lock(draft_id: str, body: Optional[dict[str, Any]] = None) -> Any:
        body = body or {}
        try:
            complete, model = _configured_complete(
                private_input=_is_private_forging_request(draft_id, body)
            )
        except _ForgePrivacyError as exc:
            return JSONResponse({"ok": False, "code": exc.code, "error": exc.detail}, status_code=403)
        try:
            result = await asyncio.to_thread(
                lock_stage_a,
                _resolve_store(),
                draft_id,
                complete=complete,
                model=model,
                auto_ready_clear=bool(body.get("auto_ready_clear", False)),
            )
        except PrivateStagingBlockedError as exc:
            return JSONResponse(
                {"ok": False, "code": exc.code, "error": str(exc)},
                status_code=_status_for_code(exc.code),
            )
        if result.get("ok") and isinstance(result.get("session"), dict):
            _broadcast_draft_updated(result["session"])
        return _result_response(result)

    @app.post("/v1/kdna/studio/sessions/{draft_id}/stage-b/triage")
    async def studio_stage_b_triage(draft_id: str, body: Optional[dict[str, Any]] = None) -> Any:
        body = body or {}
        _is_private_forging_request(draft_id, body)
        try:
            result = await asyncio.to_thread(
                run_stage_b_triage,
                _resolve_store(),
                draft_id,
                auto_ready_clear=bool(body.get("auto_ready_clear", False)),
            )
        except PrivateStagingBlockedError as exc:
            return JSONResponse(
                {"ok": False, "code": exc.code, "error": str(exc)},
                status_code=_status_for_code(exc.code),
            )
        if result.get("ok") and isinstance(result.get("session"), dict):
            _broadcast_draft_updated(result["session"])
        return _result_response(result)

    @app.patch("/v1/kdna/studio/sessions/{draft_id}/graph")
    def studio_update_graph(draft_id: str, body: dict[str, Any]) -> Any:
        body = body or {}
        result = update_session_graph(
            _resolve_store(),
            draft_id,
            tier=body.get("tier") if body.get("tier") in (1, 2, 3) else None,
            highest_question=body.get("highest_question") if "highest_question" in body else None,
            asset_boundaries=body.get("asset_boundaries") if "asset_boundaries" in body else None,
            worldview=body.get("worldview") if isinstance(body.get("worldview"), list) else None,
            value_order=body.get("value_order") if isinstance(body.get("value_order"), list) else None,
            relationships=body.get("relationships") if isinstance(body.get("relationships"), list) else None,
            reading_sections=body.get("reading_sections") if isinstance(body.get("reading_sections"), list) else None,
        )
        if result.get("ok") and isinstance(result.get("session"), dict):
            _broadcast_draft_updated(result["session"])
        return _result_response(result)

    @app.get("/v1/kdna/studio/vaults")
    def studio_list_vaults() -> dict[str, Any]:
        vault_mgr = MasterVaultManager()
        return {"ok": True, "vaults": vault_mgr.list_vaults()}

    @app.get("/v1/kdna/studio/vaults/{asset_uid}")
    def studio_get_vault(asset_uid: str) -> Any:
        vault_mgr = MasterVaultManager()
        proj = vault_mgr.read_project(asset_uid)
        if not proj:
            return JSONResponse(
                {"ok": False, "code": "KDNA_STUDIO_VAULT_NOT_FOUND", "error": f"vault '{asset_uid}' not found"},
                status_code=404,
            )
        claims = vault_mgr.read_raw_claims(asset_uid)
        return {
            "ok": True,
            "vault": {
                **proj,
                "vault_dir": str(vault_mgr.vault_dir(asset_uid)),
                "raw_claims_count": len(claims),
            },
        }

    @app.post("/v1/kdna/studio/vaults/{asset_uid}/iterate")
    def studio_iterate_vault(asset_uid: str, body: Optional[dict[str, Any]] = None) -> Any:
        body = body or {}
        try:
            result = iterate_from_vault(
                _resolve_store(),
                asset_uid,
                library=_resolve_library(),
                source_passphrase=_text(body.get("source_passphrase") or body.get("sourcePassphrase")) or None,
                private_forging=_body_requests_private_forging(body),
            )
        except PrivateStagingBlockedError as exc:
            return JSONResponse(
                {"ok": False, "code": exc.code, "error": str(exc)},
                status_code=_status_for_code(exc.code),
            )
        if result.get("ok") and isinstance(result.get("session"), dict):
            _broadcast_draft_updated(result["session"])
        return _result_response(result)

    # ------------------------------------------------------------------ #
    # M3: 4-Metric Deterministic Health Meter & Real KDNA CLI Sandbox A/B
    # ------------------------------------------------------------------ #

    @app.get("/v1/kdna/studio/sessions/{draft_id}/health")
    async def studio_get_health(draft_id: str, probe_cli: bool = True) -> Any:
        result = await asyncio.to_thread(
            get_studio_health,
            _resolve_store(),
            draft_id,
            library=_resolve_library(),
            probe_cli=probe_cli,
        )
        return _result_response(result)

    @app.post("/v1/kdna/studio/sessions/{draft_id}/sandbox-ab")
    async def studio_sandbox_ab(draft_id: str, body: Optional[dict[str, Any]] = None) -> Any:
        body = body or {}
        try:
            complete, model = _configured_complete(
                private_input=_is_private_forging_request(draft_id, body)
            )
        except _ForgePrivacyError as exc:
            return JSONResponse({"ok": False, "code": exc.code, "error": exc.detail}, status_code=403)
        result = await asyncio.to_thread(
            run_studio_sandbox_ab,
            _resolve_store(),
            draft_id,
            prompt=_text(body.get("prompt")) or None,
            case_kind=_text(body.get("case_kind") or body.get("caseKind")) or "custom",
            local_file_path=_text(body.get("local_file_path") or body.get("localFilePath")) or None,
            complete=complete,
            model=model,
            library=_resolve_library(),
            source_passphrase=_text(body.get("source_passphrase") or body.get("sourcePassphrase")) or None,
        )
        return _result_response(result)

    @app.post("/v1/kdna/studio/sessions/{draft_id}/sandbox-ab/writeback")
    def studio_sandbox_ab_writeback(draft_id: str, body: dict[str, Any]) -> Any:
        body = body or {}
        result = writeback_sandbox_counterexample(
            _resolve_store(),
            draft_id,
            judgment_id=_text(body.get("judgment_id") or body.get("judgmentId")) or None,
            field=_text(body.get("field")) or "boundaries",
            note=_text(body.get("note")),
            prompt=_text(body.get("prompt")),
        )
        if result.get("ok") and isinstance(result.get("session"), dict):
            _broadcast_draft_updated(result["session"])
        return _result_response(result)


__all__ = ["register_creation_studio_routes"]
