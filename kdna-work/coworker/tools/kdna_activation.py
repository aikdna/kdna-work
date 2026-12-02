"""KDNA asset activation state — file-first, user-visible, user-controlled.

Phase 6 of the kdna work roadmap aligns with the KDNA official Host guidance:

  * file-first         — activation state lives in a plain JSON file the user can
                         open and inspect, never hidden in a DB blob;
  * user-authorized    — an asset only becomes "active" after the user has seen
                         its LoadPlan and explicitly confirmed (the GUI drives
                         that confirmation; this store records the outcome);
  * visible active     — at most ONE asset is active per workspace at a time, and
                         that fact is queryable so the UI can always show it;
  * disable/switch/    — every activation carries a lifecycle state
    rollback             (active / disabled) and enough identity (asset id,
                         version, container digest) to switch or roll back.

Storage layout (``<workspace>/.coworker/kdna-activation.json``)::

    {
      "version": 1,
      "active": "<absolute asset path or null>",
      "assets": {
        "<absolute asset path>": {
          "path": "...",
          "asset_id": "kdna:example:content-review",
          "version": "1.0.0",
          "digest": "sha256:...",
          "profile": "compact",
          "state": "active",          # active | disabled
          "activated_at": "2026-08-01T12:00:00Z",
          "plan_summary": {...},       # LoadPlan decision snapshot
          "capsule_summary": {...}     # compact Runtime Capsule projection
        }
      }
    }

The capsule stored here is the *compact profile* projection — the artifact KDNA
explicitly designs for safe consumption. Raw payload bytes are never persisted.
"""

from __future__ import annotations

import json
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from . import kdna_core as _core
from . import kdna_native as _native

_STORE_VERSION = 1
_STATE_FILE = "kdna-activation.json"
_VALID_STATES = ("active", "disabled")


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _extract_identity(capsule: Any, plan: Any, inspect_layout: Any) -> dict[str, Any]:
    """Pull stable identity fields (asset_id / version / digest / title) out of the
    heterogeneous shapes the Python Core / pinned native CLI may return. Tolerant of
    missing keys — returns ``None`` for anything it can't find rather than raising."""
    identity: dict[str, Any] = {
        "asset_id": None,
        "version": None,
        "digest": None,
        "title": None,
    }

    def _probe(obj: Any) -> None:
        if not isinstance(obj, dict):
            return
        for key in ("asset_id", "assetId", "id"):
            if identity["asset_id"] is None and isinstance(obj.get(key), str) and obj.get(key):
                identity["asset_id"] = obj[key]
        for key in ("version", "asset_version"):
            if identity["version"] is None and isinstance(obj.get(key), str) and obj.get(key):
                identity["version"] = obj[key]
        if identity["title"] is None and isinstance(obj.get("title"), str) and obj.get("title"):
            identity["title"] = obj["title"]
        for key in ("digest", "container_digest", "containerDigest", "sha256", "source_fingerprint"):
            val = obj.get(key)
            if identity["digest"] is None and isinstance(val, str) and val:
                identity["digest"] = val
        if identity["digest"] is None and isinstance(obj.get("digests"), dict):
            entry_a = obj["digests"].get("A")
            if isinstance(entry_a, str) and entry_a:
                identity["digest"] = entry_a
            elif isinstance(entry_a, dict) and isinstance(entry_a.get("observed"), str) and entry_a.get("observed"):
                identity["digest"] = entry_a["observed"]

    # Probe the most authoritative sources first.
    for source in (capsule, plan, inspect_layout):
        _probe(source)
        if isinstance(source, dict):
            # Identity is often nested under manifest / asset / identity / context.
            for nested_key in ("asset", "manifest", "identity", "context", "container", "input_fingerprint"):
                _probe(source.get(nested_key))
    return identity


def _summarise_capsule(capsule: Any) -> dict[str, Any]:
    """Return a compact, UI-friendly summary of a Runtime Capsule.

    We keep the whole compact-profile capsule (it is the sanctioned consumption
    artifact) but guarantee it is JSON-serialisable and bounded, so a malformed
    projection can never break the activation store.
    """
    try:
        return json.loads(json.dumps(capsule, default=str))
    except (TypeError, ValueError):
        return {"raw_type": type(capsule).__name__, "repr": repr(capsule)[:2000]}


def _resolve_asset_path(asset_path: Any) -> tuple[Optional[str], Optional[dict[str, Any]]]:
    if not isinstance(asset_path, str) or not asset_path.strip() or "\x00" in asset_path:
        return None, {
            "ok": False,
            "error": "KDNA_PATH_INVALID",
            "message": "资产路径无效（必须为不含空字节的非空字符串）",
        }
    try:
        return str(Path(asset_path).expanduser().resolve()), None
    except (ValueError, OSError) as exc:
        return None, {
            "ok": False,
            "error": "KDNA_PATH_INVALID",
            "message": f"资产路径无法解析：{exc}",
        }


class KdnaActivationStore:
    """Per-workspace activation ledger backed by a single JSON file."""

    def __init__(self, workspace_root: str | Path) -> None:
        self.workspace = Path(workspace_root).expanduser().resolve()
        self._dir = self.workspace / ".coworker"
        self._file = self._dir / _STATE_FILE
        self._lock = threading.Lock()

    # ------------------------------------------------------------------ #
    # Persistence
    # ------------------------------------------------------------------ #
    def _read(self) -> dict[str, Any]:
        if not self._file.exists():
            return {"version": _STORE_VERSION, "active": None, "assets": {}}
        try:
            data = json.loads(self._file.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return {"version": _STORE_VERSION, "active": None, "assets": {}}
        data.setdefault("version", _STORE_VERSION)
        data.setdefault("active", None)
        data.setdefault("assets", {})
        return data

    def _write(self, data: dict[str, Any]) -> None:
        self._dir.mkdir(parents=True, exist_ok=True)
        tmp = self._file.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        tmp.replace(self._file)

    # ------------------------------------------------------------------ #
    # Queries
    # ------------------------------------------------------------------ #
    def status(self) -> dict[str, Any]:
        """Full activation snapshot for the workspace (used by the GUI)."""
        with self._lock:
            data = self._read()
        active_path = data.get("active")
        active_record = data["assets"].get(active_path) if active_path else None
        return {
            "workspace": str(self.workspace),
            "store_file": str(self._file),
            "active": active_path,
            "active_record": active_record,
            "assets": list(data["assets"].values()),
            "backend": _core.core_status(),
            "native": _native.status(),
        }

    def get_active(self) -> Optional[dict[str, Any]]:
        with self._lock:
            data = self._read()
        active = data.get("active")
        return data["assets"].get(active) if active else None

    # ------------------------------------------------------------------ #
    # Mutations
    # ------------------------------------------------------------------ #
    def activate(
        self,
        asset_path: str,
        profile: Optional[str] = None,
        *,
        confirmed: bool = False,
        password: Optional[str] = None,
    ) -> dict[str, Any]:
        """Run the consumption contract and record an activation.

        Steps (mirrors inspect → plan-load → authorize → load):
          1. plan-load — must yield ``can_load_now`` (else we refuse); a supplied
             ``password`` on a licensed-password asset moves it to
             "unverified" (KDNA_AUTH_PASSWORD_UNVERIFIED), which counts as
             authorized-to-try — the real check is the decryption in step 2;
          2. load      — project the Runtime Capsule at ``profile`` (decrypts a
             password-protected asset with ``password``, fail closed on wrong);
          3. persist   — mark this asset active, demote any previous active.

        ``confirmed`` must be True — it records that the caller (the GUI, after
        showing the LoadPlan to the user) obtained explicit authorization. We
        refuse to activate without it so activation can never be silent.
        """
        abs_path, path_err = _resolve_asset_path(asset_path)
        if path_err is not None or abs_path is None:
            return path_err or {"ok": False, "error": "KDNA_PATH_INVALID"}
        if not confirmed:
            return {
                "ok": False,
                "error": "activation requires explicit user authorization (confirmed=true)",
            }

        # No explicit profile → the consumption-profile switch decides, with the
        # old-asset fallback (联动待命): an asset lacking the preferred profile
        # degrades to its default/compact profile instead of failing.
        if profile is None:
            profile = _core.select_profile(abs_path, workspace=str(self.workspace))[
                "profile"
            ]

        plan = _core.plan_load(abs_path, workspace=str(self.workspace), password=password)
        if not plan.get("ok"):
            return {
                "ok": False,
                "error": "plan-load failed",
                "message": plan.get("message") or plan.get("error") or "plan-load failed",
                "versions": plan.get("versions"),
                "detail": plan,
            }

        # The Python Core and pinned native CLI both return the plan under "plan".
        plan_payload = plan.get("plan") or plan.get("json") or {}
        can_load = _read_can_load(plan_payload)
        # A supplied password on a needs_password asset reports
        # KDNA_AUTH_PASSWORD_UNVERIFIED — authorized-to-try (mirror of the JS
        # loadAuthorized gate). Decryption below is the authoritative check.
        password_unverified = (
            bool(password)
            and isinstance(plan_payload, dict)
            and plan_payload.get("state") == "needs_password"
            and any(
                (i or {}).get("code") == "KDNA_AUTH_PASSWORD_UNVERIFIED"
                for i in (plan_payload.get("issues") or [])
            )
        )
        if can_load is False and not password_unverified:
            return {
                "ok": False,
                "error": "asset is not loadable right now",
                "message": (
                    ((plan_payload.get("issues") or [{}])[0] or {}).get("message")
                    if isinstance(plan_payload, dict)
                    else None
                )
                or "asset is not loadable right now",
                "versions": plan.get("versions"),
                "plan": plan_payload,
            }

        loaded = _core.load(
            abs_path, profile=profile, workspace=str(self.workspace), password=password
        )
        if not loaded.get("ok"):
            return {
                "ok": False,
                "error": "load failed",
                "message": loaded.get("message") or loaded.get("error") or "load failed",
                "versions": loaded.get("versions"),
                "detail": loaded,
            }
        capsule = loaded.get("capsule") or loaded.get("json") or {}

        inspected = _core.inspect(abs_path, workspace=str(self.workspace))
        layout = inspected.get("layout") or inspected.get("json") or {}
        identity = _extract_identity(capsule, plan_payload, layout)

        record: dict[str, Any] = {
            "path": abs_path,
            "name": Path(abs_path).name,
            "asset_id": identity["asset_id"],
            "version": identity["version"],
            "digest": identity["digest"],
            "profile": profile,
            "state": "active",
            "activated_at": _now_iso(),
            "plan_summary": _summarise_capsule(plan_payload),
            "capsule_summary": _summarise_capsule(capsule),
        }
        if identity.get("title"):
            record["title"] = identity["title"]
        if loaded.get("engine"):
            record["engine"] = loaded["engine"]
        if loaded.get("versions"):
            record["versions"] = loaded["versions"]

        with self._lock:
            data = self._read()
            # Demote any currently-active asset to disabled (single-active rule).
            prev_active = data.get("active")
            if prev_active and prev_active in data["assets"] and prev_active != abs_path:
                data["assets"][prev_active]["state"] = "disabled"
            data["assets"][abs_path] = record
            data["active"] = abs_path
            self._write(data)

        return {
            "ok": True,
            "activation": record,
            "engine": loaded.get("engine"),
            "versions": loaded.get("versions"),
        }

    def deactivate(self, asset_path: Optional[str] = None) -> dict[str, Any]:
        """Clear the active asset (optionally a specific one). Never deletes the
        historical record — it stays as ``disabled`` for rollback."""
        with self._lock:
            data = self._read()
            active = data.get("active")
            if asset_path:
                abs_path, path_err = _resolve_asset_path(asset_path)
                if path_err is not None or abs_path is None:
                    return path_err or {"ok": False, "error": "KDNA_PATH_INVALID"}
                if active == abs_path:
                    data["active"] = None
                    if abs_path in data["assets"]:
                        data["assets"][abs_path]["state"] = "disabled"
            else:
                if active and active in data["assets"]:
                    data["assets"][active]["state"] = "disabled"
                data["active"] = None
            self._write(data)
        return {"ok": True, "active": None}

    def set_state(self, asset_path: str, state: str) -> dict[str, Any]:
        """Enable/disable a recorded activation. Enabling an asset makes it the
        active one (single-active rule applies)."""
        if state not in _VALID_STATES:
            return {"ok": False, "error": f"state must be one of {_VALID_STATES}"}
        abs_path, path_err = _resolve_asset_path(asset_path)
        if path_err is not None or abs_path is None:
            return path_err or {"ok": False, "error": "KDNA_PATH_INVALID"}
        with self._lock:
            data = self._read()
            if abs_path not in data["assets"]:
                return {"ok": False, "error": "asset has no activation record"}
            data["assets"][abs_path]["state"] = state
            if state == "active":
                # Demote others, promote this one.
                for path, rec in data["assets"].items():
                    if path != abs_path:
                        rec["state"] = "disabled"
                data["active"] = abs_path
            elif data.get("active") == abs_path:
                data["active"] = None
            self._write(data)
        return {"ok": True, "active": data.get("active"), "state": state}


def _read_can_load(plan_payload: Any) -> Optional[bool]:
    """Extract a boolean loadability signal from a heterogeneous LoadPlan."""
    if not isinstance(plan_payload, dict):
        return None
    for key in ("can_load_now", "canLoadNow", "loadable", "ready"):
        if key in plan_payload:
            return bool(plan_payload[key])
    state = plan_payload.get("state")
    if isinstance(state, str):
        return state.lower() in ("ready", "loadable", "ok")
    return None
