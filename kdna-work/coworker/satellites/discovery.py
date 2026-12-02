"""Satellite app discovery — the discovery-based integration layer for capability apps.

Optional capability plugins are never imported or hardcoded in core paths. This
module is the one place that *discovers* them from a local registry config
(`satellites.json` in the state dir), reads their app manifest, negotiates the
manifest schema coordinate, and turns the result into (a) presentable
`SatelliteApp` records and (b) `MCPServerDef` entries the standard MCP client
already knows how to run.

The registry config maps a satellite to its app-manifest path and its stdio MCP launch
command — the manifest alone only carries the tool *prefix* and entry *name*, not a resolvable
process path, so the launch command is configuration, not code.

Version negotiation (plan §D5.6): every manifest carries a `schema` coordinate. Known family
members parse normally; an unknown/missing coordinate is NOT hard-parsed — the satellite is
reported unavailable with a reason and simply omitted from the mounted servers, never raising.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from ..mcp.config import MCPServerDef
from ..secrets import SecretStore, state_dir

# Known satellite app-manifest schema coordinates.
KNOWN_MANIFEST_SCHEMAS = frozenset(
    {
        "satellite.app-manifest@0.1.0",
    }
)


def satellite_config_path() -> Path:
    return state_dir() / "satellites.json"


@dataclass
class SatelliteApp:
    """A discovered satellite's manifest, in a shape safe to present and to mount."""

    id: str
    name: str
    version: str
    description: str
    schema: str
    schema_ok: bool
    # Non-empty when schema_ok is False: the degradation reason (D5.6 — never a crash).
    schema_error: str = ""
    # The workflow's display name (manifest ``workflow.name``), surfaced for the
    # W-8a stage machine; the UX Chinese name is a Work-side concern (R2).
    workflow_name: str = ""
    # The entry stage id (manifest ``workflow.entryStage``).
    entry_stage: str = ""
    # Presentable workflow stage machine — the FULL stage objects
    # (id/label/gate/produces/requires/description), or None if unparsable.
    workflow: Optional[list[dict[str, Any]]] = None
    # MCP surface facts for presentation (never the launch command).
    transport: str = "stdio"
    tool_prefix: str = ""
    mcp_entry: str = ""
    # The stdio launch def, only when schema_ok AND the registry supplied an `mcp` block.
    # Absent → the satellite is discovered/presented but not mountable.
    mcp: Optional[MCPServerDef] = None
    manifest_path: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "version": self.version,
            "description": self.description,
            "schema": self.schema,
            "schema_ok": self.schema_ok,
            "schema_error": self.schema_error,
            "workflow": self.workflow,
            "workflowName": self.workflow_name,
            "entryStage": self.entry_stage,
            "mcp": {
                "transport": self.transport,
                "toolPrefix": self.tool_prefix,
                "entry": self.mcp_entry,
            },
        }


def _read_config() -> dict[str, Any]:
    try:
        raw = json.loads(satellite_config_path().read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return raw if isinstance(raw, dict) else {}


def _read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _check_schema(schema: Any) -> tuple[bool, str]:
    if not isinstance(schema, str) or not schema.strip():
        return False, "manifest is missing its schema coordinate"
    if schema in KNOWN_MANIFEST_SCHEMAS:
        return True, ""
    return False, f"unsupported manifest schema {schema!r}"


def _mcp_section(protocol: dict[str, Any]) -> dict[str, Any]:
    """The MCP surface is nested (`protocol.mcp.{...}`) on the generalized family schema and
    flat (`protocol.{transport,toolPrefix}`) on the pre-generalization baseline — read both."""
    nested = protocol.get("mcp")
    return nested if isinstance(nested, dict) else {}


def _parse_manifest(
    entry: dict[str, Any], manifest_path: Path
) -> SatelliteApp:
    try:
        raw = _read_json(manifest_path)
    except (OSError, json.JSONDecodeError) as exc:
        return SatelliteApp(
            id="",
            name="",
            version="",
            description="",
            schema="",
            schema_ok=False,
            schema_error=f"manifest not readable: {exc}",
            manifest_path=str(manifest_path),
        )
    if not isinstance(raw, dict):
        return SatelliteApp(
            id="",
            name="",
            version="",
            description="",
            schema="",
            schema_ok=False,
            schema_error="manifest root is not a JSON object",
            manifest_path=str(manifest_path),
        )

    schema = raw.get("schema", "")
    schema_ok, schema_error = _check_schema(schema)
    app = raw.get("app") or {}
    protocol = raw.get("protocol") or {}
    mcp_section = _mcp_section(protocol)
    wf = raw.get("workflow")
    workflow = wf.get("stages") if isinstance(wf, dict) else None
    workflow_name = str(wf.get("name", "")) if isinstance(wf, dict) else ""
    entry_stage = str(wf.get("entryStage", "")) if isinstance(wf, dict) else ""

    result = SatelliteApp(
        id=str(app.get("id", "")),
        name=str(app.get("name", "")),
        version=str(app.get("version", "")),
        description=str(app.get("description", "")),
        schema=schema,
        schema_ok=schema_ok,
        schema_error=schema_error,
        workflow_name=workflow_name,
        entry_stage=entry_stage,
        workflow=workflow,
        transport=str(mcp_section.get("transport") or protocol.get("transport") or "stdio"),
        tool_prefix=str(mcp_section.get("toolPrefix") or protocol.get("toolPrefix") or ""),
        mcp_entry=str(mcp_section.get("entry") or protocol.get("entry") or ""),
        manifest_path=str(manifest_path),
    )

    if schema_ok:
        result.mcp = _mcp_def(entry.get("mcp"), result)
    return result


def _mcp_def(mcp: Any, app: SatelliteApp) -> Optional[MCPServerDef]:
    """Build the stdio launch def for a discovered satellite. No launch block (or a blocked/
    disabled one) means the satellite is discovered but not mountable."""
    if not isinstance(mcp, dict):
        return None
    if mcp.get("disabled"):
        return None
    command = mcp.get("command")
    if not command:
        return None
    name = (app.id or "").strip()
    if not name:
        return None
    trust = str(mcp.get("trust", "")).lower()
    if trust not in ("trusted", "gated", "blocked"):
        trust = "gated"
    return MCPServerDef(
        name=name,
        transport="stdio",
        command=str(command),
        args=[str(a) for a in (mcp.get("args") or [])],
        env={str(k): str(v) for k, v in (mcp.get("env") or {}).items()},
        cwd=str(mcp["cwd"]) if mcp.get("cwd") else None,
        enabled=True,
        trust=trust,
        requires_approval=trust != "trusted",
    )


def discover_satellites() -> list[SatelliteApp]:
    """Read the registry, load + negotiate every manifest. Never raises: unreadable or
    unsupported entries degrade to an unavailable `SatelliteApp` with a reason."""
    out: list[SatelliteApp] = []
    for entry in _read_config().get("satellites") or []:
        if not isinstance(entry, dict):
            continue
        manifest = entry.get("manifest")
        if not isinstance(manifest, str) or not manifest.strip():
            continue
        out.append(_parse_manifest(entry, Path(manifest).expanduser()))
    return out


def load_satellite_mcp_servers(secrets: Optional[SecretStore] = None) -> list[MCPServerDef]:
    """The mountable stdio servers for discovered satellites — only schema-ok entries that
    also declared a launch command. `${VAR}` refs resolve through the SecretStore like the
    generic MCP config does."""
    secrets = secrets or SecretStore()
    servers: list[MCPServerDef] = []
    for app in discover_satellites():
        if not app.schema_ok or app.mcp is None:
            continue
        servers.append(_resolve_env(app.mcp, secrets))
    return servers


def _resolve_env(server: MCPServerDef, secrets: SecretStore) -> MCPServerDef:
    resolved = secrets.resolve(
        {
            "command": server.command,
            "args": server.args,
            "env": server.env,
        }
    )
    server.command = resolved["command"]
    server.args = resolved["args"]
    server.env = resolved["env"]
    return server
