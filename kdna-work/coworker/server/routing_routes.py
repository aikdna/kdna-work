"""Modular HTTP routes for Lead/Worker dual-model routing settings and per-session limits (Wave E · Pillar E2).

Mount in ``coworker.server.app.create_app`` with one call::

    from .routing_routes import register_routing_routes
    register_routing_routes(app, manager)

Endpoints:
* ``GET  /v1/settings/routing``
* ``POST /v1/settings/routing``
* ``GET  /v1/sessions/{session_id}/limits``
* ``POST /v1/sessions/{session_id}/limits``

Security invariants:
* ``/v1/sessions/{session_id}/limits`` strictly enforces ``assistant_access.check``
  and ``assistant_project_runtime.protected_session`` (returning 403 on unauthorized
  or protected sessions) and rejects negative, NaN, infinite, boolean, or non-numeric
  limit values with 400 (never silently clamping bad client input).
* Global ``POST /v1/settings/routing`` never silently mutates protected or
  assistant-bound engines.
"""

from __future__ import annotations

import json
import math
import os
from pathlib import Path
import tempfile
import threading
from typing import Any, Optional

from fastapi import Body, FastAPI
from fastapi.responses import JSONResponse

from ..config import (
    load_config,
    routing_settings,
    save_routing_settings,
)


MAX_COST_LIMIT_USD = 10_000.0
MAX_SESSION_COST_LIMIT_USD = 10_000.0
MAX_WALL_SECONDS = 86_400.0
MAX_STEP_LIMIT = 10_000
MAX_TURN_TOKEN_LIMIT = 100_000_000
MAX_FORMAT_ERROR_LIMIT = 1_000
MAX_MODEL_ID_LENGTH = 200

ALLOWED_ROUTING_KEYS: frozenset[str] = frozenset(
    {
        "enabled",
        "dual_model_routing",
        "lead_model",
        "worker_model",
        "capability_gateway",
        "persist",
        "session_id",
    }
)
_SET_LIMITS_CANONICAL_KEYS: tuple[str, ...] = (
    "max_steps",
    "max_cost_usd",
    "session_cost_limit_usd",
    "turn_token_limit",
    "wall_seconds",
    "format_error_limit",
)


def _clean_str(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _validate_model_id(field: str, value: Any) -> tuple[Optional[str], Optional[str]]:
    if not isinstance(value, str):
        return None, f"{field} must be a string"
    if len(value) > MAX_MODEL_ID_LENGTH:
        return None, f"{field} must be at most {MAX_MODEL_ID_LENGTH} characters"
    if any(ch in value for ch in ("\r", "\n", "\x00")) or any(
        ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value
    ):
        return None, f"{field} contains forbidden control characters"
    return value.strip(), None


_LOCK_INIT_GUARD = threading.Lock()
_SESSION_LIMITS_FILENAME = "session_limits.json"


def _is_protected_or_bound_session(manager: Any, sid: str) -> bool:
    if not sid or sid.startswith("__"):
        return True
    if manager is None:
        return False
    access = getattr(manager, "assistant_access", None)
    if access is not None:
        binding = getattr(access, "binding", None)
        if callable(binding):
            try:
                if binding(sid):
                    return True
            except Exception:
                return True
    runtime = getattr(manager, "assistant_project_runtime", None)
    if runtime is not None:
        protected = getattr(runtime, "protected_session", None)
        if callable(protected):
            try:
                if protected(sid):
                    return True
            except Exception:
                return True
    tasks = getattr(manager, "assistant_tasks", None)
    if tasks is not None:
        for_session = getattr(tasks, "for_session", None)
        if callable(for_session):
            try:
                if for_session(sid):
                    return True
            except Exception:
                return True
    is_proj_attempt = getattr(manager, "_is_project_attempt", None)
    if callable(is_proj_attempt):
        try:
            if is_proj_attempt(sid):
                return True
        except Exception:
            return True
    engines = getattr(manager, "_engines", None)
    if isinstance(engines, dict):
        eng = engines.get(sid)
        if eng is not None and (
            getattr(eng, "_routing_isolated", False)
            or getattr(eng, "assistant_id", "")
            or getattr(eng, "project_id", "")
            or getattr(eng, "project_member_id", "")
        ):
            return True
    store = getattr(manager, "session_store", None)
    if store is not None:
        pm_binding = getattr(store, "project_member_binding", None)
        if callable(pm_binding):
            try:
                pid, mid = pm_binding(sid)
                if pid or mid:
                    return True
            except Exception:
                return True
    return False


def _validate_nonneg_float(
    field: str, value: Any, *, max_value: Optional[float] = None
) -> tuple[Optional[float], Optional[str]]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None, f"{field} must be a finite number >= 0"
    try:
        num = float(value)
    except OverflowError:
        return None, f"{field} exceeds maximum allowed value"
    if not math.isfinite(num) or num < 0.0:
        return None, f"{field} must be a finite number >= 0"
    if max_value is not None and num > max_value:
        return None, f"{field} must be <= {max_value:g}"
    return num, None


def _validate_nonneg_int(
    field: str, value: Any, *, max_value: Optional[int] = None
) -> tuple[Optional[int], Optional[str]]:
    if isinstance(value, bool):
        return None, f"{field} must be a non-negative integer"
    if isinstance(value, int):
        if value < 0:
            return None, f"{field} must be a non-negative integer"
        if max_value is not None and value > max_value:
            return None, f"{field} must be <= {max_value}"
        return value, None
    if isinstance(value, float):
        if not math.isfinite(value) or value < 0.0 or not value.is_integer():
            return None, f"{field} must be a non-negative integer"
        if max_value is not None and value > max_value:
            return None, f"{field} must be <= {max_value}"
        return int(value), None
    return None, f"{field} must be a non-negative integer"


def pending_session_limits_lock(
    manager: Any, fallback: Optional[threading.RLock] = None
) -> threading.RLock:
    """Return the shared ``threading.RLock`` on ``manager._pending_session_limits_lock``
    (lazily initialized under ``_LOCK_INIT_GUARD``) so routes and ``SessionManager.get_engine()``
    serialize every read/write/pop/engine-registration atomically."""
    if manager is None:
        return fallback if fallback is not None else threading.RLock()
    existing = getattr(manager, "_pending_session_limits_lock", None)
    if existing is not None and hasattr(existing, "__enter__"):
        return existing
    with _LOCK_INIT_GUARD:
        existing = getattr(manager, "_pending_session_limits_lock", None)
        if existing is not None and hasattr(existing, "__enter__"):
            return existing
        lk = fallback if fallback is not None else threading.RLock()
        try:
            setattr(manager, "_pending_session_limits_lock", lk)
        except Exception:
            return lk
        return lk


def _pending_limits_store(
    manager: Any, fallback: dict[str, dict[str, Any]]
) -> dict[str, dict[str, Any]]:
    """Return ``manager._pending_session_limits`` (lazily initialized) so cold-session limits
    are visible to ``SessionManager.get_engine()`` rather than trapped in a route closure."""
    if manager is None:
        return fallback
    store = getattr(manager, "_pending_session_limits", None)
    if not isinstance(store, dict):
        store = {}
        try:
            setattr(manager, "_pending_session_limits", store)
        except Exception:
            return fallback
    return store


def _limits_store_path(manager: Any) -> Optional[Path]:
    """Optional durable JSON path under ``manager.data_dir`` so per-session limits survive
    engine eviction and sidecar restarts (None for stub managers without ``data_dir``)."""
    if manager is None:
        return None
    data_dir = getattr(manager, "data_dir", None)
    if isinstance(data_dir, (str, Path)) and str(data_dir).strip():
        try:
            return Path(data_dir).expanduser() / _SESSION_LIMITS_FILENAME
        except (OSError, RuntimeError, ValueError):
            return None
    return None


def _normalize_limits_dict(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        return {}
    out: dict[str, Any] = {}
    if "max_cost_usd" in raw and raw["max_cost_usd"] is not None:
        out["max_cost_usd"] = raw["max_cost_usd"]
    elif "turn_cost_limit_usd" in raw and raw["turn_cost_limit_usd"] is not None:
        out["max_cost_usd"] = raw["turn_cost_limit_usd"]
    for key in _SET_LIMITS_CANONICAL_KEYS:
        if key == "max_cost_usd":
            continue
        if key in raw and raw[key] is not None:
            out[key] = raw[key]
    return out


def _read_persisted_limits(manager: Any) -> dict[str, dict[str, Any]]:
    path = _limits_store_path(manager)
    if path is None:
        return {}
    try:
        if path.parent.is_symlink() or path.is_symlink() or not path.is_file():
            return {}
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return {}
    if not isinstance(data, dict):
        return {}
    out: dict[str, dict[str, Any]] = {}
    for k, v in data.items():
        if isinstance(k, str) and k and isinstance(v, dict):
            norm = _normalize_limits_dict(v)
            if norm:
                out[k] = norm
    return out


def _write_persisted_limits(manager: Any, data: dict[str, dict[str, Any]]) -> None:
    path = _limits_store_path(manager)
    if path is None:
        return
    try:
        if path.parent.is_symlink() or path.is_symlink():
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.parent.is_symlink():
            return
        fd, tmp_name = tempfile.mkstemp(
            prefix=".session-limits-", suffix=".json", dir=str(path.parent)
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(data, handle, ensure_ascii=False, sort_keys=True)
                handle.flush()
                os.fsync(handle.fileno())
            os.chmod(tmp_name, 0o600)
            os.replace(tmp_name, path)
        except BaseException:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise
    except OSError:
        return


def _persist_session_limits_entry(
    manager: Any, session_id: str, updates: dict[str, Any]
) -> dict[str, Any]:
    """Merge ``updates`` into the persisted limits record for ``session_id`` (caller holds lock)."""
    sid = _clean_str(session_id)
    norm_updates = _normalize_limits_dict(updates)
    if not sid or not norm_updates:
        return {}
    all_saved = _read_persisted_limits(manager)
    merged = dict(all_saved.get(sid) or {})
    merged.update(norm_updates)
    all_saved[sid] = merged
    _write_persisted_limits(manager, all_saved)
    return merged


def pop_pending_session_limits(manager: Any, session_id: str) -> dict[str, Any]:
    """Pop and normalize pending cold-session limits from ``manager._pending_session_limits``.

    Returns keyword arguments accepted by :meth:`TurnEngine.set_limits` (empty dict if none).
    """
    sid = _clean_str(session_id)
    if not sid or manager is None:
        return {}
    with pending_session_limits_lock(manager):
        store = getattr(manager, "_pending_session_limits", None)
        if not isinstance(store, dict):
            return {}
        raw = store.pop(sid, None)
    return _normalize_limits_dict(raw)


def apply_pending_session_limits(
    manager: Any, session_id: str, engine: Any
) -> Optional[dict[str, Any]]:
    """Consume any pending limits (and restore durable persisted limits) for ``session_id``
    on ``manager`` and apply them to ``engine`` under ``manager._pending_session_limits_lock``."""
    sid = _clean_str(session_id)
    if not sid or manager is None or engine is None or not hasattr(engine, "set_limits"):
        return None
    with pending_session_limits_lock(manager):
        persisted = _normalize_limits_dict(_read_persisted_limits(manager).get(sid))
        pending = pop_pending_session_limits(manager, sid)
        merged = {**persisted, **pending}
        if pending and _limits_store_path(manager) is not None:
            _persist_session_limits_entry(manager, sid, merged)
        if not merged:
            return None
        return engine.set_limits(**merged)


def _default_limits_snapshot(overrides: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    cfg = load_config()
    enabled = bool(getattr(cfg, "turn_limits_enabled", True))
    snap = {
        "max_steps": int(cfg.turn_step_limit) if enabled else 0,
        "max_cost_usd": float(cfg.turn_cost_limit_usd) if enabled else 0.0,
        "session_cost_limit_usd": float(cfg.session_cost_limit_usd) if enabled else 0.0,
        "turn_token_limit": int(cfg.turn_token_limit) if enabled else 0,
        "wall_seconds": float(cfg.turn_wall_time_limit_seconds) if enabled else 0.0,
        "format_error_limit": int(cfg.max_consecutive_format_errors) if enabled else 0,
        "turn_cost_usd": None,
        "session_cost_usd": 0.0,
        "cost_known": False,
        "turn_total_tokens": 0,
        "session_tokens": 0,
    }
    if overrides:
        if "max_cost_usd" in overrides:
            snap["max_cost_usd"] = overrides["max_cost_usd"]
        elif "turn_cost_limit_usd" in overrides:
            snap["max_cost_usd"] = overrides["turn_cost_limit_usd"]
        for key in (
            "max_steps",
            "session_cost_limit_usd",
            "turn_token_limit",
            "wall_seconds",
            "format_error_limit",
        ):
            if key in overrides:
                snap[key] = overrides[key]
    return snap


def register_routing_routes(app: FastAPI, manager: Any = None) -> None:
    """Attach routing-settings and per-session limits routes to ``app``."""

    fallback_lock = threading.RLock()
    fallback_pending_limits: dict[str, dict[str, Any]] = {}
    lock = pending_session_limits_lock(manager, fallback_lock)
    if manager is not None:
        _pending_limits_store(manager, fallback_pending_limits)

    def _guard_session(sid: str, *, mutate: bool) -> Optional[JSONResponse]:
        if not sid:
            return None
        if sid.startswith("__"):
            return JSONResponse(
                {"ok": False, "code": "internal_session_read_only"},
                status_code=403,
            )
        access = getattr(manager, "assistant_access", None)
        if access is not None:
            from ..assistant_access import request_lease
            from ..super_assistant import AssistantIdentityError

            lease = request_lease.get()
            try:
                access.check(sid, lease)
            except AssistantIdentityError as exc:
                return JSONResponse({"ok": False, "code": str(exc)}, status_code=403)
        runtime = getattr(manager, "assistant_project_runtime", None)
        if runtime is not None and runtime.protected_session(sid):
            return JSONResponse(
                {"ok": False, "code": "assistant_project_session_read_only"},
                status_code=403,
            )
        if _is_protected_or_bound_session(manager, sid):
            return JSONResponse(
                {"ok": False, "code": "protected_session_forbidden"},
                status_code=403,
            )
        return None

    def _live_engine(sid: str) -> Any:
        engines = getattr(manager, "_engines", None)
        if isinstance(engines, dict) and sid:
            return engines.get(sid)
        return None

    def _session_exists(sid: str) -> bool:
        if _live_engine(sid) is not None:
            return True
        store = getattr(manager, "session_store", None)
        if store is None:
            return False
        for attr in ("get", "load", "exists"):
            fn = getattr(store, attr, None)
            if callable(fn):
                try:
                    found = fn(sid)
                    if found:
                        return True
                except Exception:
                    continue
        return False

    def _routing_payload(
        settings: dict[str, Any],
        *,
        scope: str = "global",
        sid: str = "",
    ) -> dict[str, Any]:
        from ..providers.matrix import model_labels

        labels = model_labels()
        default_model = ""
        if manager is not None:
            default_model = str(getattr(manager, "model", "") or "").strip()

        available: list[str] = []
        got_configured_models = False
        get_settings_fn = getattr(manager, "get_settings", None) if manager is not None else None
        if callable(get_settings_fn):
            try:
                mgr_settings = get_settings_fn()
            except Exception:
                mgr_settings = None
            if isinstance(mgr_settings, dict):
                if not default_model and isinstance(mgr_settings.get("model"), str):
                    default_model = mgr_settings["model"].strip()
                if isinstance(mgr_settings.get("models"), list):
                    available = [
                        m.strip()
                        for m in mgr_settings["models"]
                        if isinstance(m, str) and m.strip()
                    ]
                    got_configured_models = True

        if not default_model:
            default_model = str(load_config().model or "").strip()

        if not got_configured_models:
            curated_fn = getattr(manager, "_curated_models", None) if manager is not None else None
            if callable(curated_fn):
                try:
                    available = [
                        str(m).strip() for m in (curated_fn() or []) if str(m).strip()
                    ]
                except Exception:
                    available = []
            if not available:
                available = list(labels.keys())

        available = list(dict.fromkeys(available))
        for extra in (default_model, settings.get("lead_model"), settings.get("worker_model")):
            s = str(extra or "").strip()
            if s and s not in available:
                available.insert(0, s)

        return {
            "ok": True,
            "scope": scope,
            "session_id": sid or None,
            "enabled": bool(settings.get("enabled", False)),
            "dual_model_routing": bool(settings.get("enabled", False)),
            "lead_model": str(settings.get("lead_model") or ""),
            "worker_model": str(settings.get("worker_model") or ""),
            "capability_gateway": bool(settings.get("capability_gateway", False)),
            "default_model": default_model,
            "available_models": available,
            "model_labels": labels,
        }

    # ------------------------------------------------------------------ #
    # GET / POST /v1/settings/routing
    # ------------------------------------------------------------------ #
    @app.get("/v1/settings/routing")
    def get_routing_settings(session_id: str = "") -> Any:
        sid = _clean_str(session_id)
        denied = _guard_session(sid, mutate=False)
        if denied is not None:
            return denied

        engine = _live_engine(sid) if sid else None
        if engine is not None and hasattr(engine, "dual_routing_snapshot"):
            return _routing_payload(engine.dual_routing_snapshot(), scope="session", sid=sid)
        return _routing_payload(routing_settings(), scope="global", sid=sid)

    @app.post("/v1/settings/routing")
    def post_routing_settings(
        body: Any = Body(default=None),
        session_id: str = "",
    ) -> Any:
        if not isinstance(body, dict):
            return JSONResponse(
                {"ok": False, "code": "invalid_routing_config", "error": "JSON object body required"},
                status_code=400,
            )
        payload_in = body

        unknown_keys = sorted(str(k) for k in payload_in.keys() if k not in ALLOWED_ROUTING_KEYS)
        if unknown_keys:
            return JSONResponse(
                {
                    "ok": False,
                    "code": "unknown_routing_field",
                    "fields": unknown_keys,
                    "error": f"Unknown routing field(s): {', '.join(unknown_keys)}",
                },
                status_code=400,
            )
        if not payload_in:
            return JSONResponse(
                {
                    "ok": False,
                    "code": "invalid_routing_config",
                    "error": "At least one routing setting field is required",
                },
                status_code=400,
            )

        query_sid, qsid_err = _validate_model_id("session_id", session_id)
        if qsid_err is not None:
            return JSONResponse(
                {"ok": False, "code": "invalid_session_id", "error": qsid_err},
                status_code=400,
            )
        assert query_sid is not None

        raw_body_sid = payload_in.get("session_id")
        body_sid = ""
        if "session_id" in payload_in and raw_body_sid is not None:
            validated_bsid, bsid_err = _validate_model_id("session_id", raw_body_sid)
            if bsid_err is not None:
                return JSONResponse(
                    {"ok": False, "code": "invalid_session_id", "error": bsid_err},
                    status_code=400,
                )
            assert validated_bsid is not None
            body_sid = validated_bsid
        if query_sid and body_sid and query_sid != body_sid:
            return JSONResponse(
                {
                    "ok": False,
                    "code": "routing_session_mismatch",
                    "error": "query session_id and body session_id do not match",
                },
                status_code=400,
            )
        target_sid = body_sid or query_sid

        denied = _guard_session(target_sid, mutate=True)
        if denied is not None:
            return denied

        enabled_val: Optional[bool] = None
        if "enabled" in payload_in:
            if not isinstance(payload_in["enabled"], bool):
                return JSONResponse(
                    {"ok": False, "code": "invalid_routing_config", "error": "enabled must be a boolean"},
                    status_code=400,
                )
            enabled_val = payload_in["enabled"]
        if "dual_model_routing" in payload_in:
            if not isinstance(payload_in["dual_model_routing"], bool):
                return JSONResponse(
                    {
                        "ok": False,
                        "code": "invalid_routing_config",
                        "error": "dual_model_routing must be a boolean",
                    },
                    status_code=400,
                )
            if enabled_val is not None and enabled_val != payload_in["dual_model_routing"]:
                return JSONResponse(
                    {
                        "ok": False,
                        "code": "invalid_routing_config",
                        "error": "enabled and dual_model_routing values disagree",
                    },
                    status_code=400,
                )
            enabled_val = payload_in["dual_model_routing"]

        lead_model: Optional[str] = None
        if "lead_model" in payload_in:
            lead_model, lead_err = _validate_model_id("lead_model", payload_in["lead_model"])
            if lead_err is not None:
                return JSONResponse(
                    {
                        "ok": False,
                        "code": "invalid_routing_config",
                        "field": "lead_model",
                        "error": lead_err,
                    },
                    status_code=400,
                )

        worker_model: Optional[str] = None
        if "worker_model" in payload_in:
            worker_model, worker_err = _validate_model_id("worker_model", payload_in["worker_model"])
            if worker_err is not None:
                return JSONResponse(
                    {
                        "ok": False,
                        "code": "invalid_routing_config",
                        "field": "worker_model",
                        "error": worker_err,
                    },
                    status_code=400,
                )

        capability_gateway: Optional[bool] = None
        if "capability_gateway" in payload_in:
            if not isinstance(payload_in["capability_gateway"], bool):
                return JSONResponse(
                    {
                        "ok": False,
                        "code": "invalid_routing_config",
                        "error": "capability_gateway must be a boolean",
                    },
                    status_code=400,
                )
            capability_gateway = payload_in["capability_gateway"]

        persist_flag = payload_in.get("persist")
        if "persist" in payload_in and not isinstance(persist_flag, bool):
            return JSONResponse(
                {"ok": False, "code": "invalid_persist_flag", "error": "persist must be a boolean"},
                status_code=400,
            )

        if (
            enabled_val is None
            and lead_model is None
            and worker_model is None
            and capability_gateway is None
        ):
            return JSONResponse(
                {
                    "ok": False,
                    "code": "invalid_routing_config",
                    "error": "At least one routing setting field is required",
                },
                status_code=400,
            )

        with lock:
            if target_sid:
                engine = _live_engine(target_sid)
                if engine is None:
                    return JSONResponse(
                        {
                            "ok": False,
                            "code": "session_not_found",
                            "error": f"Live session not found: {target_sid}",
                        },
                        status_code=404,
                    )
                if hasattr(engine, "set_dual_routing"):
                    snap = engine.set_dual_routing(
                        enabled=enabled_val,
                        lead_model=lead_model,
                        worker_model=worker_model,
                        capability_gateway=capability_gateway,
                    )
                else:
                    snap = routing_settings()
                if persist_flag is True:
                    save_routing_settings(
                        enabled=enabled_val,
                        lead_model=lead_model,
                        worker_model=worker_model,
                        capability_gateway=capability_gateway,
                    )
                scope = "session"
            else:
                if persist_flag is not False:
                    snap = save_routing_settings(
                        enabled=enabled_val,
                        lead_model=lead_model,
                        worker_model=worker_model,
                        capability_gateway=capability_gateway,
                    )
                else:
                    snap = routing_settings()
                    if enabled_val is not None:
                        snap["enabled"] = enabled_val
                        snap["dual_model_routing"] = enabled_val
                    if lead_model is not None:
                        snap["lead_model"] = lead_model
                    if worker_model is not None:
                        snap["worker_model"] = worker_model
                    if capability_gateway is not None:
                        snap["capability_gateway"] = capability_gateway
                engines = getattr(manager, "_engines", None)
                if isinstance(engines, dict):
                    for sid_key, eng in list(engines.items()):
                        if (
                            getattr(eng, "_routing_isolated", False)
                            or _is_protected_or_bound_session(manager, sid_key)
                        ):
                            continue
                        if hasattr(eng, "set_dual_routing"):
                            eng.set_dual_routing(
                                enabled=enabled_val,
                                lead_model=lead_model,
                                worker_model=worker_model,
                                capability_gateway=capability_gateway,
                            )
                scope = "global"

        notify = getattr(manager, "notify_data_changed", None)
        if callable(notify):
            try:
                notify("settings")
            except Exception:
                pass
        return _routing_payload(snap, scope=scope, sid=target_sid)

    # ------------------------------------------------------------------ #
    # GET / POST /v1/sessions/{session_id}/limits
    # ------------------------------------------------------------------ #
    @app.get("/v1/sessions/{session_id}/limits")
    def get_session_limits(session_id: str) -> Any:
        sid = _clean_str(session_id)
        if not sid:
            return JSONResponse(
                {"ok": False, "code": "invalid_session_id", "error": "session_id is required"},
                status_code=400,
            )
        denied = _guard_session(sid, mutate=False)
        if denied is not None:
            return denied

        with lock:
            engine = _live_engine(sid)
            if engine is not None and hasattr(engine, "limits_snapshot"):
                snap = engine.limits_snapshot()
                return {
                    "ok": True,
                    "session_id": sid,
                    "live": True,
                    "turn_cost_limit_usd": snap["max_cost_usd"],
                    **snap,
                }
            if not _session_exists(sid):
                return JSONResponse(
                    {"ok": False, "code": "session_not_found", "error": f"Session not found: {sid}"},
                    status_code=404,
                )
            pending_store = _pending_limits_store(manager, fallback_pending_limits)
            persisted = _read_persisted_limits(manager).get(sid) or {}
            overrides = {**persisted, **dict(pending_store.get(sid) or {})}
        snap = _default_limits_snapshot(overrides)
        return {
            "ok": True,
            "session_id": sid,
            "live": False,
            "turn_cost_limit_usd": snap["max_cost_usd"],
            **snap,
        }

    @app.post("/v1/sessions/{session_id}/limits")
    def post_session_limits(session_id: str, body: Any = Body(default=None)) -> Any:
        sid = _clean_str(session_id)
        if not sid:
            return JSONResponse(
                {"ok": False, "code": "invalid_session_id", "error": "session_id is required"},
                status_code=400,
            )
        denied = _guard_session(sid, mutate=True)
        if denied is not None:
            return denied

        if not isinstance(body, dict):
            return JSONResponse(
                {"ok": False, "code": "invalid_limit_value", "error": "JSON object body required"},
                status_code=400,
            )

        # Canonical keys, backward-compatible aliases, and explicit upper bounds.
        float_specs: tuple[tuple[str, tuple[str, ...], float], ...] = (
            ("max_cost_usd", ("max_cost_usd", "turn_cost_limit_usd"), MAX_COST_LIMIT_USD),
            (
                "session_cost_limit_usd",
                ("session_cost_limit_usd",),
                MAX_SESSION_COST_LIMIT_USD,
            ),
            ("wall_seconds", ("wall_seconds", "turn_wall_time_limit_seconds"), MAX_WALL_SECONDS),
        )
        int_specs: tuple[tuple[str, tuple[str, ...], int], ...] = (
            ("max_steps", ("max_steps", "turn_step_limit"), MAX_STEP_LIMIT),
            ("turn_token_limit", ("turn_token_limit",), MAX_TURN_TOKEN_LIMIT),
            (
                "format_error_limit",
                ("format_error_limit", "max_consecutive_format_errors"),
                MAX_FORMAT_ERROR_LIMIT,
            ),
        )
        allowed_keys = {k for _, aliases, _ in (*float_specs, *int_specs) for k in aliases}
        unknown_keys = sorted(str(k) for k in body.keys() if k not in allowed_keys)
        if unknown_keys:
            return JSONResponse(
                {
                    "ok": False,
                    "code": "unknown_limit_field",
                    "fields": unknown_keys,
                    "error": f"Unknown limit field(s): {', '.join(unknown_keys)}",
                },
                status_code=400,
            )

        validated: dict[str, Any] = {}
        for canonical, aliases, max_bound in float_specs:
            present = [(k, body[k]) for k in aliases if k in body and body[k] is not None]
            if not present:
                continue
            parsed_vals: list[float] = []
            for key_name, raw_val in present:
                val, err = _validate_nonneg_float(key_name, raw_val, max_value=max_bound)
                if err is not None:
                    return JSONResponse(
                        {"ok": False, "code": "invalid_limit_value", "field": key_name, "error": err},
                        status_code=400,
                    )
                assert val is not None
                parsed_vals.append(val)
            if len(parsed_vals) > 1 and not math.isclose(parsed_vals[0], parsed_vals[1], rel_tol=1e-9, abs_tol=1e-9):
                return JSONResponse(
                    {
                        "ok": False,
                        "code": "conflicting_limit_fields",
                        "field": canonical,
                        "error": f"Conflicting values for {canonical}",
                    },
                    status_code=400,
                )
            validated[canonical] = parsed_vals[0]

        for canonical, aliases, max_bound in int_specs:
            present = [(k, body[k]) for k in aliases if k in body and body[k] is not None]
            if not present:
                continue
            parsed_ints: list[int] = []
            for key_name, raw_val in present:
                val, err = _validate_nonneg_int(key_name, raw_val, max_value=max_bound)
                if err is not None:
                    return JSONResponse(
                        {"ok": False, "code": "invalid_limit_value", "field": key_name, "error": err},
                        status_code=400,
                    )
                assert val is not None
                parsed_ints.append(val)
            if len(parsed_ints) > 1 and parsed_ints[0] != parsed_ints[1]:
                return JSONResponse(
                    {
                        "ok": False,
                        "code": "conflicting_limit_fields",
                        "field": canonical,
                        "error": f"Conflicting values for {canonical}",
                    },
                    status_code=400,
                )
            validated[canonical] = parsed_ints[0]

        if not validated:
            return JSONResponse(
                {
                    "ok": False,
                    "code": "invalid_limit_value",
                    "error": "At least one valid limit field is required",
                },
                status_code=400,
            )

        with lock:
            engine = _live_engine(sid)
            if engine is not None and hasattr(engine, "set_limits"):
                snap = engine.set_limits(**validated)
                _persist_session_limits_entry(manager, sid, validated)
                live = True
            else:
                if not _session_exists(sid):
                    return JSONResponse(
                        {"ok": False, "code": "session_not_found", "error": f"Session not found: {sid}"},
                        status_code=404,
                    )
                pending_store = _pending_limits_store(manager, fallback_pending_limits)
                persisted = _read_persisted_limits(manager).get(sid) or {}
                merged = {**persisted, **dict(pending_store.get(sid) or {})}
                merged.update(validated)
                if "max_cost_usd" in merged:
                    merged["turn_cost_limit_usd"] = merged["max_cost_usd"]
                pending_store[sid] = merged
                _persist_session_limits_entry(manager, sid, merged)
                snap = _default_limits_snapshot(merged)
                live = False

        notify = getattr(manager, "notify_data_changed", None)
        if callable(notify):
            try:
                notify("sessions")
            except Exception:
                pass
        return {
            "ok": True,
            "session_id": sid,
            "live": live,
            "turn_cost_limit_usd": snap["max_cost_usd"],
            **snap,
        }


__all__ = [
    "ALLOWED_ROUTING_KEYS",
    "MAX_COST_LIMIT_USD",
    "MAX_FORMAT_ERROR_LIMIT",
    "MAX_MODEL_ID_LENGTH",
    "MAX_SESSION_COST_LIMIT_USD",
    "MAX_STEP_LIMIT",
    "MAX_TURN_TOKEN_LIMIT",
    "MAX_WALL_SECONDS",
    "apply_pending_session_limits",
    "pending_session_limits_lock",
    "pop_pending_session_limits",
    "register_routing_routes",
]
