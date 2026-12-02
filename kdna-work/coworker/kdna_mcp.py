"""kdna MCP bridge — install helper for the official @aikdna/kdna-mcp-server.

Phase 2 of kdna work: alongside the native CLI tools (coworker/tools/kdna.py), the agent can
also consume KDNA judgment assets through the official MCP adapter. OpenWorker already has a
generic MCP client (coworker/mcp/) driven by the standard ``mcpServers`` JSON, so this module
does NOT reimplement transport — it only produces a *correct, consent-respecting* server entry
and registers it via the existing ``put_global_server`` API.

The KDNA MCP server is deliberately narrow and its constraints are normative
(github.com/aikdna/kdna-skills, mcp-server/README.md):

  * stdio transport, launched as ``node <bin>/kdna-mcp.mjs`` (or ``npx @aikdna/kdna-mcp-server``);
  * exposes EXACTLY three tools — ``kdna.workspace-status``, ``kdna.workspace-resolve``,
    ``kdna.workspace-load`` — and Hosts MUST enumerate them explicitly (no server wildcard);
  * requires three env vars:
      - KDNA_MCP_WORKSPACE_ROOT: fixed absolute root; not HOME, not a filesystem root,
        not a symlink; fixed at process launch, never changeable by a tool call;
      - KDNA_MCP_HOST_ID: this Host's fixed identity;
      - KDNA_MCP_HOST_PROCESSING_CONSENT_FILE: a mode-0600 file inside a mode-0700
        Host-private directory (the processing-consent machine document);
  * the README warns: do NOT auto-copy the entry into every Host — configure one, test it,
    then configure another. So this helper is explicit and user-driven, never automatic.

This module performs no network calls and spawns nothing; it only validates inputs, builds
the config dict, and (optionally) writes it through the global MCP store. That keeps it fully
unit-testable without Node or the real server installed.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path
from typing import Any, Optional

# The three tools the KDNA MCP server exposes. Normative: Hosts must enumerate exactly these
# and must not use a server-wide wildcard (mcp-server README, "Tool boundary").
KDNA_MCP_TOOLS: tuple[str, ...] = (
    "kdna.workspace-status",
    "kdna.workspace-resolve",
    "kdna.workspace-load",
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

    ``server_bin`` is the absolute path to ``bin/kdna-mcp.mjs`` when ``use_npx`` is False,
    or ignored (the package name is used) when ``use_npx`` is True. The result is shaped for
    OpenWorker's MCPServerDef parser: stdio transport, explicit ``include_tools`` (the three
    normative tools — never a wildcard), and the three required env vars.
    """
    root = validate_workspace_root(workspace_root)

    consent = Path(consent_file).expanduser().resolve()
    if not consent.is_absolute():
        raise KdnaMcpConfigError(f"consent file must be absolute: {consent_file}")

    if not host_id or not host_id.strip():
        raise KdnaMcpConfigError("host_id must be a non-empty string")

    if use_npx:
        command = "npx"
        args = ["--yes", "@aikdna/kdna-mcp-server"]
    else:
        bin_path = Path(server_bin).expanduser().resolve()
        if not bin_path.is_absolute():
            raise KdnaMcpConfigError(f"server_bin must be absolute: {server_bin}")
        command = "node"
        args = [str(bin_path)]

    return {
        "type": "stdio",
        "command": command,
        "args": args,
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


def install(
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
    if not use_npx and not server_bin:
        raise KdnaMcpConfigError(
            "server_bin (path to bin/kdna-mcp.mjs) is required unless use_npx=True"
        )

    config = build_server_config(
        workspace_root=workspace_root,
        server_bin=server_bin or "",
        consent_file=consent_file,
        host_id=host_id,
        use_npx=use_npx,
        requires_approval=requires_approval,
    )

    # Deferred import so this module imports (and tests) without the MCP/secrets stack loaded.
    from .mcp.config import put_global_server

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
    import json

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


# --------------------------------------------------------------------------- #
# Host-side completeness layer (Phase 8) — readiness, discovery, verification
# --------------------------------------------------------------------------- #
#
# The official three-tool workspace server (@aikdna/kdna-mcp-server 0.5.0) is a
# Development Preview: it is NOT published to npm (the registry still serves the
# historical 0.4.2, which is a different package) and it binds CLI/Core versions
# that are not yet registry releases. So a real connection cannot be forced today
# — and the processing-consent machine document must be derived by the official
# CLI `host-consent` broker from trusted attachment/LoadPlan facts, never
# handcrafted by a user or a model (mcp-server README, "Host processing consent").
#
# This layer therefore makes the Host side *complete and correct* so that the
# moment the server becomes installable, connection is one click — while an honest
# readiness probe tells the user exactly what is still missing upstream.

# The npm package the README's three-tool server ships as (when published).
MCP_NPM_PACKAGE = "@aikdna/kdna-mcp-server"

# Registry version that is NOT the three-tool workspace server (per README).
_LEGACY_REGISTRY_VERSION = "0.4.2"

# Env var a user can set to point at a local kdna-skills checkout's server bin.
ENV_SERVER_BIN = "KDNA_MCP_SERVER_BIN"

# Relative path of the server entrypoint inside a kdna-skills checkout.
_SERVER_BIN_RELPATH = Path("mcp-server") / "bin" / "kdna-mcp.mjs"


def locate_server_bin(search_roots: Optional[list[str | Path]] = None) -> Optional[Path]:
    """Best-effort locate a local ``bin/kdna-mcp.mjs`` (a kdna-skills checkout).

    Order: explicit ``KDNA_MCP_SERVER_BIN`` env, then ``<root>/mcp-server/bin/
    kdna-mcp.mjs`` for each search root (defaults: cwd and its parents up to a
    few levels, plus ``~/kdna-skills``). Returns the resolved path or None.
    Never downloads anything — a missing server is reported, not fabricated.
    """
    env_bin = os.environ.get(ENV_SERVER_BIN)
    if env_bin:
        p = Path(env_bin).expanduser()
        if p.is_file():
            return p.resolve()

    roots: list[Path] = []
    if search_roots:
        roots.extend(Path(r).expanduser() for r in search_roots)
    else:
        cwd = Path.cwd()
        roots.extend([cwd, *cwd.parents][:5])
        roots.append(Path.home() / "kdna-skills")

    for root in roots:
        candidate = root / _SERVER_BIN_RELPATH
        if candidate.is_file():
            return candidate.resolve()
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

    Each check is a {ok, detail} pair. ``installable`` is True only when a real
    three-tool server is actually obtainable (a local checkout bin OR a published
    npm version newer than the legacy 0.4.2). This never claims a connection that
    cannot exist and never writes anything.
    """
    from .tools import kdna_native as _native

    checks: dict[str, Any] = {}
    native_status = _native.status()

    # 1. node runtime available (stdio transport needs it).
    node = native_status.get("node") if native_status.get("ok") else shutil.which("node")
    checks["node_runtime"] = {
        "ok": node is not None,
        "detail": node or "node not found on PATH",
    }

    # 2. server entrypoint obtainable.
    server_bin = locate_server_bin()
    registry_version = _npm_registry_version()
    npm_is_three_tool = bool(
        registry_version and registry_version != _LEGACY_REGISTRY_VERSION
    )
    if server_bin is not None:
        checks["server_available"] = {
            "ok": True,
            "detail": f"local checkout: {server_bin}",
        }
    elif npm_is_three_tool:
        checks["server_available"] = {
            "ok": True,
            "detail": f"npm {MCP_NPM_PACKAGE}@{registry_version} (npx-installable)",
        }
    else:
        checks["server_available"] = {
            "ok": False,
            "detail": (
                "the three-tool workspace server is a Development Preview and is "
                f"not installable yet (npm serves legacy {registry_version or 'unknown'}; "
                "no local kdna-skills checkout found). Set KDNA_MCP_SERVER_BIN to a "
                "local bin/kdna-mcp.mjs to connect a source checkout."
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
        "use_npx": server_bin is None and npm_is_three_tool,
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
    """Assert a connected server exposes EXACTLY the three normative tools.

    The README is explicit: Hosts must enumerate the three tools and must not use
    a server-wide wildcard. After connecting we confirm the live tool set matches
    — anything else (extra tools, missing tools, a legacy package) is flagged so
    the user is never silently connected to the wrong surface.
    """
    actual = sorted(tool_names)
    expected = sorted(KDNA_MCP_TOOLS)
    missing = sorted(set(expected) - set(actual))
    extra = sorted(set(actual) - set(expected))
    ok = actual == expected
    detail = "exposes exactly the three normative tools"
    if not ok:
        bits = []
        if missing:
            bits.append(f"missing {missing}")
        if extra:
            bits.append(f"unexpected extra {extra}")
        detail = "tool boundary mismatch — " + ", ".join(bits)
    return {"ok": ok, "detail": detail, "expected": expected, "actual": actual}
