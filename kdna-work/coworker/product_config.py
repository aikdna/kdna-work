"""VS Code-style ``product.json`` overlay loader and pure-local capability resolver.

This module is strictly local and performs **zero network calls** (Zero Cloud Heartbeat). It separates
the Apache-2.0 open-source default posture (account-free local core, ``cloudIdentity.enabled: false``,
``companionEdge.mode: "developer_only"``) from optional self-hosted or commercial distribution
overlays supplied via ``product.json`` or ``KDNWORK_PRODUCT_JSON``.
"""

from __future__ import annotations

import copy
import json
import logging
import os
import sys
from pathlib import Path
from typing import Any, Iterable, Mapping

from .edge.mode import EDGE_MODE_SEALED, resolve_edge_mode

logger = logging.getLogger(__name__)

ENV_PRODUCT_JSON = "KDNWORK_PRODUCT_JSON"
ENV_COMPANION_EDGE = "KDNWORK_COMPANION_EDGE"
ENV_MOBILE_PAIRING_MODE = "KDNWORK_MOBILE_PAIRING_MODE"
ENV_CLOUD_SIGNIN_ENABLED = "KDNWORK_CLOUD_SIGNIN_ENABLED"

DEFAULT_PROTOCOL_DOC = "docs/protocols/companion-edge.md"

COMPANION_EDGE_MODES = frozenset({"developer_only", "enabled", "account_gated"})

DEFAULT_PRODUCT_CONFIG: dict[str, Any] = {
    "name": "KDNA Work",
    "distribution": "oss",
    "cloudIdentity": {
        "enabled": False,
        "providers": {},
    },
    "companionEdge": {
        "mode": "developer_only",
        "packagedEnabled": False,
        "defaultEdgeMode": EDGE_MODE_SEALED,
        "managedRelayUrl": None,
        "protocolDoc": DEFAULT_PROTOCOL_DOC,
    },
}


def product_json_path(*, env: Mapping[str, str] | None = None) -> Path | None:
    """Locate the active ``product.json`` file without performing any network I/O.

    Resolution order:
    1. Explicit ``KDNWORK_PRODUCT_JSON`` environment override.
    2. Bundled PyInstaller ``_MEIPASS/product.json`` or executable-adjacent ``product.json``.
    3. Repository/package root ``kdna-work/product.json``.
    """
    env_map = os.environ if env is None else env
    raw_override = str(env_map.get(ENV_PRODUCT_JSON, "") or "").strip()
    if raw_override:
        return Path(raw_override).expanduser()

    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidate = Path(meipass) / "product.json"
        if candidate.is_file():
            return candidate
        exe_candidate = Path(sys.executable).resolve().parent / "product.json"
        if exe_candidate.is_file():
            return exe_candidate

    repo_candidate = Path(__file__).resolve().parents[1] / "product.json"
    if repo_candidate.is_file():
        return repo_candidate
    return None


def _merge_product_config(raw: Mapping[str, Any] | None) -> dict[str, Any]:
    cfg = copy.deepcopy(DEFAULT_PRODUCT_CONFIG)
    if not isinstance(raw, Mapping):
        return cfg

    name = raw.get("name")
    if isinstance(name, str) and name.strip():
        cfg["name"] = name.strip()

    distribution = raw.get("distribution")
    if isinstance(distribution, str) and distribution.strip():
        cfg["distribution"] = distribution.strip()

    raw_cloud = raw.get("cloudIdentity")
    if isinstance(raw_cloud, Mapping):
        if "enabled" in raw_cloud:
            cfg["cloudIdentity"]["enabled"] = bool(raw_cloud.get("enabled"))
        raw_providers = raw_cloud.get("providers")
        if isinstance(raw_providers, Mapping):
            cfg["cloudIdentity"]["providers"] = copy.deepcopy(dict(raw_providers))

    raw_edge = raw.get("companionEdge")
    if isinstance(raw_edge, Mapping):
        raw_mode = str(raw_edge.get("mode") or "").strip().lower()
        if raw_mode in COMPANION_EDGE_MODES:
            cfg["companionEdge"]["mode"] = raw_mode
        cfg["companionEdge"]["packagedEnabled"] = raw_edge.get("packagedEnabled") is True
        raw_default_edge = raw_edge.get("defaultEdgeMode")
        if isinstance(raw_default_edge, str) and raw_default_edge.strip():
            cfg["companionEdge"]["defaultEdgeMode"] = (
                EDGE_MODE_SEALED if raw_default_edge.strip() == EDGE_MODE_SEALED else "plain"
            )
        if "managedRelayUrl" in raw_edge:
            relay_val = raw_edge.get("managedRelayUrl")
            cfg["companionEdge"]["managedRelayUrl"] = (
                str(relay_val).strip() if isinstance(relay_val, str) and relay_val.strip() else None
            )
        raw_doc = raw_edge.get("protocolDoc")
        if isinstance(raw_doc, str) and raw_doc.strip():
            cfg["companionEdge"]["protocolDoc"] = raw_doc.strip()

    return cfg


def load_product_config(
    path: str | Path | None = None,
    *,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Load and normalize ``product.json`` (or return clean OSS defaults on absence/error)."""
    target = Path(path).expanduser() if path is not None else product_json_path(env=env)
    if target is None or not target.is_file():
        return copy.deepcopy(DEFAULT_PRODUCT_CONFIG)
    try:
        loaded = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError) as exc:
        logger.warning("Failed to read product config %s (%s); using OSS defaults", target, exc)
        return copy.deepcopy(DEFAULT_PRODUCT_CONFIG)
    if not isinstance(loaded, Mapping):
        logger.warning("Invalid product config %s (expected JSON object); using OSS defaults", target)
        return copy.deepcopy(DEFAULT_PRODUCT_CONFIG)
    return _merge_product_config(loaded)


def packaged_companion_disabled(*, env: Mapping[str, str] | None = None) -> bool:
    """Return True when running from a packaged bundle with companion edge disabled.

    Respects explicit ``KDNWORK_COMPANION_EDGE=enabled`` / ``KDNWORK_MOBILE_PAIRING_MODE=enabled``
    and ``KDNWORK_PRODUCT_JSON`` overlays via ``load_product_config()``, while keeping the
    packaged default (``packagedEnabled: false``) disabled by default.
    """
    bundle = getattr(sys, "_MEIPASS", None)
    if bundle is None:
        return False
    env_map = os.environ if env is None else env
    raw_ce = str(env_map.get(ENV_COMPANION_EDGE, "") or "").strip().lower()
    raw_mp = str(env_map.get(ENV_MOBILE_PAIRING_MODE, "") or "").strip().lower()
    if raw_ce == "enabled" or raw_mp == "enabled":
        return False
    if raw_ce in ("disabled", "0", "false", "off"):
        return True
    raw_override = str(env_map.get(ENV_PRODUCT_JSON, "") or "").strip()
    if raw_override:
        config = load_product_config(env=env_map)
    else:
        config = load_product_config(Path(bundle) / "product.json", env=env_map)
    return not config["companionEdge"]["packagedEnabled"]


def product_cloud_identity_enabled(
    product_config: Mapping[str, Any] | None = None,
    *,
    env: Mapping[str, str] | None = None,
) -> bool:
    """Return whether the active product overlay enables cloud identity sign-in."""
    cfg = _merge_product_config(product_config) if product_config is not None else load_product_config(env=env)
    return bool((cfg.get("cloudIdentity") or {}).get("enabled", False))


def product_provider_base_url(
    region: str,
    product_config: Mapping[str, Any] | None = None,
    *,
    env: Mapping[str, str] | None = None,
) -> str | None:
    """Return an optional cloud identity provider base URL from ``product.json`` for ``region``."""
    cfg = _merge_product_config(product_config) if product_config is not None else load_product_config(env=env)
    providers = (cfg.get("cloudIdentity") or {}).get("providers")
    if not isinstance(providers, Mapping):
        return None
    entry = providers.get(region)
    if isinstance(entry, str) and entry.strip():
        return entry.strip().rstrip("/")
    if isinstance(entry, Mapping):
        for key in ("baseUrl", "base_url", "url"):
            val = entry.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip().rstrip("/")
    return None


def resolve_capabilities(
    *,
    product_config: Mapping[str, Any] | None = None,
    env: Mapping[str, str] | None = None,
    mobile_relay_ws_url: str | None = None,
    paired_device_count: int = 0,
    signed_in: bool = False,
    session_capabilities: Iterable[str] | None = None,
    session_capability_notice: str | None = None,
    cloud_identity_enabled: bool | None = None,
) -> dict[str, Any]:
    """Resolve the pure-local ``/v1/capabilities`` contract (zero network calls).

    Companion edge resolution order:
    0. Phone pairing disabled in the packaged product -> ``disabled``.
    1. ``KDNWORK_COMPANION_EDGE=enabled`` (or ``KDNWORK_MOBILE_PAIRING_MODE=enabled``),
       OR ``mobile_relay_ws_url`` configured, OR ``paired_device_count > 0`` -> ``ready``.
    2. ``product.json`` ``companionEdge.mode == "enabled"`` -> ``ready``.
    3. ``product.json`` ``companionEdge.mode == "account_gated"``:
       - not ``signed_in`` -> ``sign_in_required``
       - ``"companion_edge"`` in ``session_capabilities`` -> ``ready``
       - else -> ``unavailable`` (carrying ``session_capability_notice``)
    4. Else (default ``"developer_only"``) -> ``developer_only``.
    """
    env_map = os.environ if env is None else env
    cfg = (
        _merge_product_config(product_config)
        if product_config is not None
        else load_product_config(env=env_map)
    )

    distribution = str(cfg.get("distribution") or "oss")

    cloud_cfg = cfg.get("cloudIdentity") if isinstance(cfg.get("cloudIdentity"), Mapping) else {}
    if cloud_identity_enabled is not None:
        resolved_cloud_enabled = bool(cloud_identity_enabled)
    else:
        raw_cloud_env = str(env_map.get(ENV_CLOUD_SIGNIN_ENABLED, "") or "").strip().lower()
        if raw_cloud_env in ("1", "true", "yes", "on"):
            resolved_cloud_enabled = True
        elif raw_cloud_env in ("0", "false", "no", "off"):
            resolved_cloud_enabled = False
        else:
            resolved_cloud_enabled = bool(cloud_cfg.get("enabled", False))

    companion_cfg = (
        cfg.get("companionEdge") if isinstance(cfg.get("companionEdge"), Mapping) else {}
    )
    protocol_doc = str(companion_cfg.get("protocolDoc") or DEFAULT_PROTOCOL_DOC)
    default_edge_mode = str(companion_cfg.get("defaultEdgeMode") or EDGE_MODE_SEALED)
    resolved_edge_mode = resolve_edge_mode(default=default_edge_mode, env=env_map)

    raw_ce = str(env_map.get(ENV_COMPANION_EDGE, "") or "").strip().lower()
    raw_mp = str(env_map.get(ENV_MOBILE_PAIRING_MODE, "") or "").strip().lower()
    explicit_env_enabled = raw_ce == "enabled" or raw_mp == "enabled"
    relay_configured = bool(str(mobile_relay_ws_url or "").strip())
    has_paired = int(paired_device_count or 0) > 0
    mode = str(companion_cfg.get("mode") or "developer_only").strip().lower()

    caps_set = {
        str(cap).strip()
        for cap in (session_capabilities or ())
        if isinstance(cap, str) and cap.strip()
    }

    notice: str | None = None
    if packaged_companion_disabled(env=env_map):
        state = "disabled"
        show_sidebar_entry = False
        show_assistant_phone_tab = False
    elif explicit_env_enabled or relay_configured or has_paired:
        state = "ready"
        show_sidebar_entry = True
        show_assistant_phone_tab = True
    elif mode == "enabled":
        state = "ready"
        show_sidebar_entry = True
        show_assistant_phone_tab = True
    elif mode == "account_gated":
        if not signed_in:
            state = "sign_in_required"
            show_sidebar_entry = False
            show_assistant_phone_tab = False
        elif "companion_edge" in caps_set:
            state = "ready"
            show_sidebar_entry = True
            show_assistant_phone_tab = True
        else:
            state = "unavailable"
            show_sidebar_entry = False
            show_assistant_phone_tab = False
            notice = (
                str(session_capability_notice)
                if session_capability_notice is not None and str(session_capability_notice).strip()
                else None
            )
    else:
        state = "developer_only"
        show_sidebar_entry = False
        show_assistant_phone_tab = False

    return {
        "distribution": distribution,
        "cloud_identity": {
            "enabled": resolved_cloud_enabled,
        },
        "companion_edge": {
            "state": state,
            "show_sidebar_entry": show_sidebar_entry,
            "show_assistant_phone_tab": show_assistant_phone_tab,
            "edge_mode": resolved_edge_mode,
            "protocol_doc": protocol_doc,
            "notice": notice,
        },
    }


__all__ = [
    "COMPANION_EDGE_MODES",
    "DEFAULT_PRODUCT_CONFIG",
    "DEFAULT_PROTOCOL_DOC",
    "ENV_CLOUD_SIGNIN_ENABLED",
    "ENV_COMPANION_EDGE",
    "ENV_MOBILE_PAIRING_MODE",
    "ENV_PRODUCT_JSON",
    "load_product_config",
    "packaged_companion_disabled",
    "product_cloud_identity_enabled",
    "product_json_path",
    "product_provider_base_url",
    "resolve_capabilities",
]
