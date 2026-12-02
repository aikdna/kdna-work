"""Satellite manifest discovery and host-side engine permission envelope.

Manifest discovery does not mount executable tools. Session execution uses only
the ordinary MCP configuration. Historical Work-owned satellite production
modules have been physically removed; retirement guards live in ``retirement``.
"""

from __future__ import annotations

from .discovery import (
    KNOWN_MANIFEST_SCHEMAS,
    SatelliteApp,
    discover_satellites,
    load_satellite_mcp_servers,
    satellite_config_path,
)
# 阶段 17l 第二步 / B15: the host-side enforcement point for an engine's self-reported
# `permissions` block. Importing it does no I/O (the registry is lazy); the resolver is wired
# into `PermissionEngine.evaluate` by `agent.build_engine`.
from .permission_envelope import (
    ENGINE_PERMISSION_CLASSES,
    NOT_ENFORCED,
    EngineEnvelopeLedger,
    EngineEnvelopeRegistry,
    EnginePermissions,
    EnvelopeVerdict,
    envelope_status,
    evaluate_engine_call,
    load_engine_permissions,
    make_engine_envelope_resolver,
    parse_engine_permissions,
)

__all__ = [
    "KNOWN_MANIFEST_SCHEMAS",
    "SatelliteApp",
    "discover_satellites",
    "load_satellite_mcp_servers",
    "satellite_config_path",
    "ENGINE_PERMISSION_CLASSES",
    "NOT_ENFORCED",
    "EngineEnvelopeLedger",
    "EngineEnvelopeRegistry",
    "EnginePermissions",
    "EnvelopeVerdict",
    "envelope_status",
    "evaluate_engine_call",
    "load_engine_permissions",
    "make_engine_envelope_resolver",
    "parse_engine_permissions",
]
