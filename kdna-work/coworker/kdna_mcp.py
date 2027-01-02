"""Configure an explicit local workspace MCP bridge and verify its tool contract.

The separately installed file-bound MCP server uses the generic MCP client and
the repository template. Only the older workspace bridge uses the workspace
root and processing-consent environment variables in this module.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any, Optional

# The legacy workspace bridge exposes these three tools.
KDNA_MCP_TOOLS: tuple[str, ...] = (
    "kdna.workspace-status",
    "kdna.workspace-resolve",
    "kdna.workspace-load",
)
# Slimmed 4-tool file-bound MCP surface (0.9.2+ / 0.10.0):
# catalog (supports overview/multi-asset options), read (supports expand handles), diff, propose.
ASSET_READ_TOOLS_SLIM: tuple[str, ...] = (
    "kdna.catalog",
    "kdna.read",
    "kdna.diff",
    "kdna.propose",
)
# Legacy 10-tool file-bound MCP surface (0.8.11).
ASSET_READ_TOOLS: tuple[str, ...] = (
    "kdna.binding-status",
    "kdna.inspect",
    "kdna.overview",
    "kdna.overview_all",
    "kdna.catalog",
    "kdna.catalog_all",
    "kdna.read",
    "kdna.expand",
    "kdna.audit",
    "kdna.cancel",
)
# Legacy 13-tool file-bound MCP surface (0.9.0 / 0.9.1: adds diff, propose, reload).
ASSET_READ_TOOLS_EXTENDED: tuple[str, ...] = (
    *ASSET_READ_TOOLS,
    "kdna.diff",
    "kdna.propose",
    "kdna.reload",
)
_LEGACY_ASSET_READ_TOOLS: tuple[str, ...] = (
    "kdna.binding-status",
    "kdna.inspect",
    "kdna.catalog",
    "kdna.catalog_all",
    "kdna.read",
    "kdna.expand",
    "kdna.audit",
    "kdna.cancel",
)
_LEGACY_SINGLE_ASSET_READ_TOOLS: tuple[str, ...] = (
    "kdna.binding-status",
    "kdna.inspect",
    "kdna.catalog",
    "kdna.read",
    "kdna.expand",
    "kdna.audit",
    "kdna.cancel",
)
_ACCEPTED_ASSET_TOOL_SETS: tuple[tuple[str, ...], ...] = (
    ASSET_READ_TOOLS_SLIM,
    ASSET_READ_TOOLS_EXTENDED,
    ASSET_READ_TOOLS,
    _LEGACY_ASSET_READ_TOOLS,
    _LEGACY_SINGLE_ASSET_READ_TOOLS,
)

# Default server name under mcpServers. Tool callables surface as mcp__kdna__kdna_workspace_*.
DEFAULT_SERVER_NAME = "kdna"

# Fixed Host identity for this product. Overridable per install.
DEFAULT_HOST_ID = "kdna-work"

# Filesystem roots that KDNA forbids as a workspace root (HOME or a fs root).
_FORBIDDEN_ROOTS = {"/", "\\"}


class KdnaMcpConfigError(ValueError):
    """Raised when a proposed KDNA MCP install violates the server's normative constraints."""


def validate_workspace_root(root: str | Path) -> Path:
    """Validate and normalize a KDNA_MCP_WORKSPACE_ROOT candidate.

    Enforces the server's launch-time rules: the path must exist, be absolute after
    resolution, be a directory, not be HOME or a filesystem root, and not be a symlink.
    Returns the resolved absolute Path; raises KdnaMcpConfigError otherwise.
    """
    p = Path(root).expanduser()

    # Must be resolvable to an absolute path.
    resolved = p.resolve()
    if not resolved.is_absolute():
        raise KdnaMcpConfigError(f"workspace root must be absolute: {root}")

    # Must exist and be a directory (the server binds to it at launch).
    if not resolved.exists():
        raise KdnaMcpConfigError(f"workspace root does not exist: {resolved}")
    if not resolved.is_dir():
        raise KdnaMcpConfigError(f"workspace root is not a directory: {resolved}")

    # Not a symlink (the server rejects symlinked roots to prevent boundary escapes).
    if p.is_symlink() or resolved.is_symlink():
        raise KdnaMcpConfigError(f"workspace root must not be a symlink: {resolved}")

    # Not a filesystem root.
    if str(resolved) in _FORBIDDEN_ROOTS or resolved.parent == resolved:
        raise KdnaMcpConfigError(f"workspace root must not be a filesystem root: {resolved}")

    # Not HOME.
    home = Path.home().resolve()
    if resolved == home:
        raise KdnaMcpConfigError("workspace root must not be the user's HOME directory")

    return resolved


def build_server_config(
    *,
    workspace_root: str | Path,
    server_bin: str,
    consent_file: str | Path,
    host_id: str = DEFAULT_HOST_ID,
    use_npx: bool = False,
    requires_approval: bool = True,
) -> dict[str, Any]:
    """Build one ``mcpServers`` entry for the KDNA MCP server.

    The workspace bridge uses a local ``bin/kdna-mcp.mjs`` with the workspace tool contract.
    The published npm server uses an asset selected at launch through the generic MCP entry.
    """
    root = validate_workspace_root(workspace_root)

    consent = Path(consent_file).expanduser().resolve()
    if not consent.is_absolute():
        raise KdnaMcpConfigError(f"consent file must be absolute: {consent_file}")

    if not host_id or not host_id.strip():
        raise KdnaMcpConfigError("host_id must be a non-empty string")

    if use_npx:
        raise KdnaMcpConfigError(
            "The workspace bridge requires a local workspace server. "
            "Use the file-bound template for the npm server."
        )
    bin_path = Path(server_bin).expanduser()
    if not bin_path.is_absolute() or not bin_path.is_file():
        raise KdnaMcpConfigError("Select the absolute path to the local workspace server entry.")
    bin_path = bin_path.resolve()
    if _is_asset_server(bin_path):
        raise KdnaMcpConfigError(
            "This server requires a file selected at startup. Use the file-bound MCP template."
        )

    return {
        "type": "stdio",
        "command": "node",
        "args": [str(bin_path)],
        "env": {
            "KDNA_MCP_WORKSPACE_ROOT": str(root),
            "KDNA_MCP_HOST_ID": host_id.strip(),
            "KDNA_MCP_HOST_PROCESSING_CONSENT_FILE": str(consent),
        },
        # Normative: enumerate the three tools exactly; never a server-wide wildcard.
        "include_tools": list(KDNA_MCP_TOOLS),
        # Consumption can project a decrypted Runtime Capsule → keep it approval-gated.
        "requires_approval": bool(requires_approval),
        "enabled": True,
    }


async def install(
    *,
    workspace_root: str | Path,
    server_bin: Optional[str] = None,
    consent_file: str | Path,
    host_id: str = DEFAULT_HOST_ID,
    server_name: str = DEFAULT_SERVER_NAME,
    use_npx: bool = False,
    requires_approval: bool = True,
) -> dict[str, Any]:
    """Build the KDNA MCP server entry and register it in the global MCP store.

    Returns the config that was written (so callers/UI can show the user exactly what was
    installed). Per the KDNA README's guidance this is an explicit, single-Host action — the
    caller decides when to run it; nothing here auto-installs.
    """
    config = build_server_config(
        workspace_root=workspace_root,
        server_bin=server_bin or "",
        consent_file=consent_file,
        host_id=host_id,
        use_npx=use_npx,
        requires_approval=requires_approval,
    )

    if not Path(config["env"]["KDNA_MCP_HOST_PROCESSING_CONSENT_FILE"]).is_file():
        raise KdnaMcpConfigError(
            "The workspace bridge requires the processing-consent file from the host-consent broker."
        )
    from .mcp.client import MCPManager
    from .mcp.config import MCPServerDef, put_global_server

    probe = MCPManager()
    try:
        tools = await probe.tools(
            MCPServerDef(
                name=server_name, transport="stdio", command=config["command"],
                args=config["args"], env=config["env"],
            )
        )
    except Exception as exc:
        raise KdnaMcpConfigError("Could not discover the local workspace server's tools.") from exc
    finally:
        await probe.aclose()
    if sorted(tool.name for tool in tools) != sorted(KDNA_MCP_TOOLS):
        raise KdnaMcpConfigError("The local server does not expose the workspace bridge tools.")

    put_global_server(server_name, config)
    return config


def preset_snippet(
    *,
    workspace_root: str,
    server_bin: str,
    consent_file: str,
    host_id: str = DEFAULT_HOST_ID,
) -> str:
    """Return a human-pasteable JSON snippet for manual install (the README's preferred path).

    Useful when the user would rather edit ``~/.config/coworker/mcp.json`` by hand than let
    kdna work write it. Mirrors the host-configuration candidate in the KDNA MCP README.
    """
    entry = build_server_config(
        workspace_root=workspace_root,
        server_bin=server_bin,
        consent_file=consent_file,
        host_id=host_id,
        use_npx=False,
    )
    # Show the shape the README documents (command/args/env); include_tools is our Host-side
    # enumeration requirement and is kept for correctness.
    return json.dumps({"mcpServers": {DEFAULT_SERVER_NAME: entry}}, indent=2)


# The published file-bound MCP server is configured through Work's generic MCP entry.
MCP_NPM_PACKAGE = "@aikdna/kdna-mcp-server"
# Default file-bound MCP template pin tracks 0.11.0 (slimmed 4-tool surface:
# kdna.catalog, kdna.read, kdna.diff, kdna.propose). _is_asset_server() accepts
# any stable SemVer >= 0.8.0 (including 0.11.x, 0.12.x, 1.x), while
# _ACCEPTED_ASSET_TOOL_SETS verifies the exact published tool surfaces.
ASSET_MCP_VERSION = "0.11.0"
_MIN_ASSET_MCP_VERSION = (0, 8, 0)
_SEMVER_STABLE_RE = re.compile(r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$")

# Env var a user can set to point at a local kdna-skills checkout's server bin.
ENV_SERVER_BIN = "KDNA_MCP_SERVER_BIN"

def locate_server_bin() -> Optional[Path]:
    """Resolve the operator's explicit local workspace entry."""
    env_bin = os.environ.get(ENV_SERVER_BIN)
    if env_bin:
        p = Path(env_bin).expanduser()
        if p.is_absolute() and p.is_file():
            return p.resolve()
    return None


def _npm_registry_version(package: str = MCP_NPM_PACKAGE) -> Optional[str]:
    """Return the latest published npm version of the package, or None.

    Network call, best-effort, short timeout. Any failure (no npm, offline,
    timeout) yields None so the probe degrades gracefully.
    """
    npm = shutil.which("npm")
    if not npm:
        return None
    try:
        proc = subprocess.run(
            [npm, "view", package, "version"],
            capture_output=True,
            text=True,
            timeout=15,
        )
    except (subprocess.TimeoutExpired, OSError):
        return None
    if proc.returncode != 0:
        return None
    version = proc.stdout.strip().splitlines()[-1].strip() if proc.stdout.strip() else ""
    return version or None


def _parse_stable_semver(version: Any) -> Optional[tuple[int, int, int]]:
    """Parse a strict stable MAJOR.MINOR.PATCH string into an integer tuple, or None."""
    if not isinstance(version, str):
        return None
    match = _SEMVER_STABLE_RE.match(version)
    if not match:
        return None
    return (int(match.group(1)), int(match.group(2)), int(match.group(3)))


def _is_asset_server(entry: Path) -> bool:
    """Identify the npm file-bound server in a local installation without executing it."""
    try:
        package = json.loads((entry.parent.parent / "package.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    if not isinstance(package, dict) or package.get("name") != MCP_NPM_PACKAGE:
        return False
    parsed = _parse_stable_semver(package.get("version"))
    return parsed is not None and parsed >= _MIN_ASSET_MCP_VERSION


def _cli_version() -> Optional[str]:
    """Return the pinned native ``kdna`` CLI version via ``kdna_native.resolve_cli()``, or None.

    Never probes a global PATH ``kdna`` binary (which may be a stale release).
    """
    from .tools import kdna_native as _native

    try:
        binding = _native.resolve_cli()
    except _native.KdnaNativeError:
        return None
    version = binding.get("cli_version")
    return str(version) if version else None


def assess_readiness(workspace_root: Optional[str | Path] = None) -> dict[str, Any]:
    """Honest, read-only readiness report for connecting the official MCP server.

    Only an explicit local entry can be considered for the workspace bridge.
    Registration verifies the advertised tools before it writes a configuration.
    """
    from .tools import kdna_native as _native

    checks: dict[str, Any] = {}
    native_status = _native.status()

    # 1. node runtime available (stdio transport needs it).
    node = shutil.which("node")
    checks["node_runtime"] = {
        "ok": node is not None,
        "detail": node or "node not found on PATH",
    }

    # 2. server entrypoint obtainable.
    server_bin = locate_server_bin()
    registry_version = _npm_registry_version()
    if server_bin is not None and not _is_asset_server(server_bin):
        checks["server_available"] = {
            "ok": True,
            "detail": "A local entry was found. Work checks its workspace tools before registration.",
        }
    else:
        checks["server_available"] = {
            "ok": False,
            "detail": (
                f"For {MCP_NPM_PACKAGE}@{ASSET_MCP_VERSION}, use the file-bound MCP template. "
                "The workspace bridge needs a local entry with the workspace tools."
            ),
        }

    # 3. Pinned native CLI present (never probes stale global PATH kdna).
    cli_ver = _cli_version()
    if cli_ver is not None and native_status.get("ok"):
        cli_detail = (
            f"pinned native kdna CLI {cli_ver} "
            f"(core {native_status.get('core_version')}, read {native_status.get('read_version')}, "
            f"source={native_status.get('source')})"
        )
    else:
        err_code = native_status.get("error") or "KDNA_CLI_UNAVAILABLE"
        err_msg = native_status.get("message") or "pinned native KDNA CLI not configured"
        cli_detail = f"pinned native kdna CLI unavailable ({err_code}: {err_msg})"
    checks["kdna_cli"] = {
        "ok": cli_ver is not None,
        "detail": cli_detail,
        **({"versions": native_status.get("versions")} if native_status.get("versions") else {}),
    }

    # 4. workspace root valid (only if one was supplied).
    if workspace_root is not None:
        try:
            resolved = validate_workspace_root(workspace_root)
            checks["workspace_root"] = {"ok": True, "detail": str(resolved)}
        except KdnaMcpConfigError as exc:
            checks["workspace_root"] = {"ok": False, "detail": str(exc)}

    installable = checks["server_available"]["ok"] and checks["node_runtime"]["ok"]
    return {
        "installable": installable,
        "checks": checks,
        "server_bin": str(server_bin) if server_bin else None,
        "registry_version": registry_version,
        "cli_version": cli_ver,
        "use_npx": False,
    }


def prepare_host_dir(base: str | Path) -> dict[str, Any]:
    """Create the Host-private directory the consent document must live in.

    Per the README the processing-consent file is a mode-0600 document inside a
    mode-0700 Host-private directory. This prepares ONLY the directory with the
    correct permissions and returns the intended consent-file path — it does NOT
    create the consent file itself, which the official CLI `host-consent` broker
    must derive from trusted attachment/LoadPlan facts (never handcrafted here).
    """
    host_dir = Path(base).expanduser().resolve()
    host_dir.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(host_dir, 0o700)
    except OSError:
        pass  # best-effort on platforms without POSIX modes
    consent_file = host_dir / "processing-consent.json"
    return {
        "host_dir": str(host_dir),
        "consent_file": str(consent_file),
        "consent_exists": consent_file.is_file(),
        "note": (
            "Directory prepared (mode 0700). The consent file itself must be "
            "produced by the official `kdna host-consent` broker from trusted "
            "attachment/LoadPlan facts — kdna work does not handcraft it."
        ),
    }


def verify_tools(tool_names: list[str]) -> dict[str, Any]:
    """Identify the exact published file-bound or legacy workspace tool set."""
    actual = sorted(tool_names)
    for allowed_set in _ACCEPTED_ASSET_TOOL_SETS:
        expected_asset = sorted(allowed_set)
        if actual == expected_asset:
            return {
                "ok": True,
                "detail": "File-bound KDNA tools verified.",
                "expected": expected_asset,
                "actual": actual,
            }
    expected = sorted(KDNA_MCP_TOOLS)
    missing = sorted(set(expected) - set(actual))
    extra = sorted(set(actual) - set(expected))
    ok = actual == expected
    detail = "Workspace bridge tools verified."
    if not ok:
        bits = []
        if missing:
            bits.append(f"missing {missing}")
        if extra:
            bits.append(f"unexpected extra {extra}")
        detail = "tool boundary mismatch — " + ", ".join(bits)
    return {"ok": ok, "detail": detail, "expected": expected, "actual": actual}
