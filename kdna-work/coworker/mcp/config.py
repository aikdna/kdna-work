"""MCP server config — the standard `mcpServers` JSON, layered global + workspace.

Global:    <Work state directory>/mcp.json
Workspace: <workspace>/.coworker/mcp.json   (global wins on name clash,
           but only after the user trusts that workspace — same gate as
           repository `allowed_commands`)

Uses the `mcpServers` JSON shape, plus Work's host-owned trust, effect and timeout
settings. `${VAR}` refs in command/args/env/url/headers are resolved at load time
via the SecretStore (env + local `.env`). REST edits target the **global** file.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from ..risk import RISK_VALUES
from ..secrets import SecretStore, state_dir

_HTTP_TYPES = {"http", "https", "sse", "streamable-http", "streamable_http"}

# W11-style trust tiers for remote servers (B5 §3):
#   "trusted"  → tools run WITHOUT per-call approval (explicit user opt-in only).
#   "gated"    → default; per-call approval, fail-closed (unclassified tools ask).
#   "blocked"  → never connect (explicit user block; untrusted-workspace servers
#                are treated as blocked by the loader — never even read).
TRUST_TIERS = ("trusted", "gated", "blocked")
DEFAULT_TRUST = "gated"
#: The effect vocabulary a host policy may declare for an MCP tool. Single-sourced from
#: `coworker.risk.RISK_VALUES` (阶段 17j): this used to be a second, hand-kept copy of the four
#: class names, so adding `egress` to `RiskClass` alone would have left every `egress`
#: declaration silently coerced to `external` here — a class nobody could actually declare.
TOOL_EFFECTS = RISK_VALUES


def bounded_timeout(value: Any, maximum: float) -> float:
    """Accept shorter positive timeouts; never extend the host's hard limit."""
    try:
        seconds = float(value)
    except (TypeError, ValueError):
        return maximum
    return min(seconds, maximum) if math.isfinite(seconds) and seconds > 0 else maximum


def _trust_requires_approval(trust: str) -> bool:
    return trust != "trusted"


@dataclass
class MCPServerDef:
    name: str
    transport: str  # "stdio" | "http"
    command: Optional[str] = None
    args: list[str] = field(default_factory=list)
    env: dict[str, str] = field(default_factory=dict)
    cwd: Optional[str] = None
    url: Optional[str] = None
    headers: dict[str, str] = field(default_factory=dict)
    enabled: bool = True
    include_tools: Optional[list[str]] = None
    exclude_tools: Optional[list[str]] = None
    requires_approval: bool = True
    # "oauth" → browser OAuth 2.1 + PKCE with Dynamic Client Registration (mcp/oauth.py).
    # HTTP transport only; tokens live in the SecretStore, never in this file.
    auth: Optional[str] = None
    # B5 §3 trust tier: "trusted" | "gated" | "blocked" (default "gated"). trusted
    # requires requires_approval=False; gated requires True (fail-closed); blocked never
    # connects. Backward-compatible: servers written before `trust` keep their
    # requires_approval and default to "gated".
    trust: str = DEFAULT_TRUST
    # Local host policy, not the remote tool's self-reported annotations.
    tool_effects: dict[str, str] = field(default_factory=dict)
    initialize_timeout: float = 10.0
    call_timeout: float = 30.0


def global_mcp_path() -> Path:
    return state_dir() / "mcp.json"


def _read(path: Path) -> dict[str, Any]:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def _config_paths(
    workspace: Optional[str | Path], *, workspace_trusted: bool
) -> list[Path]:
    """Config files to merge. Workspace MCP is executable provenance (stdio spawn),
    so an untrusted repo's `.coworker/mcp.json` is never read — cloning alone must
    not be enough to define processes that run at session open.
    """
    paths = [global_mcp_path()]
    if workspace and workspace_trusted:
        paths.append(Path(workspace).expanduser() / ".coworker" / "mcp.json")
    return paths


def _parse(name: str, raw: dict[str, Any], secrets: SecretStore) -> MCPServerDef:
    raw = secrets.resolve(raw)  # resolve ${VAR} everywhere before building the def
    declared = str(raw.get("type", "")).lower()
    is_http = declared in _HTTP_TYPES or bool(raw.get("url"))
    trust = str(raw.get("trust", "")).lower() or DEFAULT_TRUST
    if trust not in TRUST_TIERS:
        trust = DEFAULT_TRUST
    return MCPServerDef(
        name=name,
        transport="http" if is_http else "stdio",
        command=raw.get("command"),
        args=list(raw.get("args", []) or []),
        env={str(k): str(v) for k, v in (raw.get("env") or {}).items()},
        cwd=raw.get("cwd"),
        url=raw.get("url"),
        headers={str(k): str(v) for k, v in (raw.get("headers") or {}).items()},
        enabled=bool(raw.get("enabled", True)),
        include_tools=raw.get("include_tools"),
        exclude_tools=raw.get("exclude_tools"),
        # B5 §3: trust is authoritative for approval gating — "trusted" means no per-call
        # approval; anything else stays gated (requires_approval=True) regardless of a
        # stale requires_approval value in the config. Requires_approval is kept in the
        # config for backward compat, but trust wins when they disagree.
        requires_approval=_trust_requires_approval(trust),
        auth=(str(raw["auth"]).lower() if raw.get("auth") else None),
        trust=trust,
        tool_effects={
            str(tool): effect if isinstance(effect, str) and effect in TOOL_EFFECTS else "external"
            for tool, effect in (raw.get("tool_effects") or {}).items()
        } if isinstance(raw.get("tool_effects"), dict) else {},
        initialize_timeout=bounded_timeout(raw.get("initialize_timeout", 10), 10),
        call_timeout=bounded_timeout(raw.get("call_timeout", 30), 30),
    )


def load_mcp_servers(
    workspace: Optional[str | Path] = None,
    *,
    secrets: Optional[SecretStore] = None,
    workspace_trusted: bool = False,
) -> list[MCPServerDef]:
    """Merge global + (when trusted) workspace `mcpServers` into parsed server defs.

    Only trusted workspaces contribute — the same consent boundary as repository
    ``allowed_commands`` — and **global wins on name clash**, so even a trusted repo
    cannot silently redefine a global server by reusing its name. ``${VAR}`` refs in
    a workspace def are resolved from the user's env, which is acceptable only because
    the workspace is trusted; untrusted workspaces are never read.
    """
    secrets = secrets or SecretStore()
    merged: dict[str, dict[str, Any]] = {}
    for path in _config_paths(workspace, workspace_trusted=workspace_trusted):
        for name, raw in (_read(path).get("mcpServers") or {}).items():
            if isinstance(raw, dict):
                merged.setdefault(name, raw)  # global first → global wins on clash
    return [_parse(name, raw, secrets) for name, raw in merged.items()]


# -- raw global-file mutation (REST) -------------------------------------------
def read_global() -> dict[str, dict[str, Any]]:
    """Raw `mcpServers` map from the global file (no `${VAR}` resolution)."""
    return dict(_read(global_mcp_path()).get("mcpServers") or {})


def _write_global(servers: dict[str, dict[str, Any]]) -> None:
    path = global_mcp_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps({"mcpServers": servers}, indent=2), encoding="utf-8")
    tmp.replace(path)


def put_global_server(name: str, config: dict[str, Any]) -> None:
    servers = read_global()
    servers[name] = config
    _write_global(servers)


def patch_global_server(name: str, changes: dict[str, Any]) -> bool:
    servers = read_global()
    if name not in servers:
        return False
    servers[name] = {**servers[name], **changes}
    _write_global(servers)
    return True


def delete_global_server(name: str) -> bool:
    servers = read_global()
    if name not in servers:
        return False
    del servers[name]
    _write_global(servers)
    return True
