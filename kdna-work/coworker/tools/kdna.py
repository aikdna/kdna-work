"""kdna tools — first-class KDNA judgment-asset lifecycle for the agent.

KDNA (github.com/aikdna/kdna) is an open judgment-asset container and protocol. A `.kdna`
file is a single portable container holding a public manifest (kdna.json), a structured
judgment payload (payload.kdnab), integrity digests, and — per exact-version contract —
optional encryption, signatures, provenance and lineage.

These tools let the agent drive the full lifecycle through natural language:

    inspect → validate → plan-load → load/project → Runtime Capsule      (consumption)
    studio create → card add → export → pack                            (authoring)

The compatible Agent consumption path is the explicit-file contract
``inspect → plan-load → authorization/integrity/compatibility → load/project → Runtime
Capsule``. Directly unpacking/decoding raw payload bytes is NOT a compatible path, so these
tools never expose raw payload internals — they always go through the official loader.

Backend strategy (2026-08):
  Core operations (inspect / validate / plan-load / load / pack) use the official
  **KDNA Python Core** (``kdna.core`` v0.6.0) for in-process, zero-Node execution.
  If the Python Core is unavailable or fails, they transparently fall back to the
  JS CLI subprocess. Studio operations (create / export) and unpack still require
  the CLI since the Python Core does not cover them yet.

Two external CLIs (fallback / studio-only):
  * ``@aikdna/kdna-cli``        → binary ``kdna``        (unpack, CLI fallback)
  * ``@aikdna/kdna-studio-cli`` → binary ``kdna-studio`` (create/card add/export)

Risk model (mirrors OpenWorker conventions):
  * read-only surfaces (inspect / validate / plan-load / load-to-stdout) → low, no approval
  * filesystem writes (pack / unpack / studio create / studio export)    → medium, approval-gated
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any, Optional

import aisuite as ai

from . import kdna_core as _core
from . import kdna_native as _native

# Cap captured CLI output so a large asset can't flood the model context.
_MAX_OUTPUT = 12_000
_DEFAULT_TIMEOUT = 60

# npm packages backing each CLI. ``kdna`` resolves exclusively via ``kdna_native.resolve_cli()``
# (never global PATH ``kdna`` or ``npx --yes``).
_KDNA_CLI_PKG = "@aikdna/kdna-cli"
_KDNA_STUDIO_PKG = "@aikdna/kdna-studio-cli"


def _resolve_native_kdna_binding() -> tuple[Optional[dict[str, Any]], Optional[dict[str, Any]]]:
    """Resolve the pinned native ``kdna`` CLI binding, or return a structured error."""
    try:
        binding = _native.resolve_cli()
    except _native.KdnaNativeError as exc:
        err = exc.as_dict()
        err["engine"] = "kdna-native"
        err["message"] = _core._human_native_error("cli", err)
        return None, err
    return binding, None


def _resolve_native_kdna_cmd() -> tuple[Optional[list[str]], Optional[dict[str, Any]]]:
    """Resolve the pinned native ``kdna`` CLI argv prefix, or return a structured error."""
    binding, err = _resolve_native_kdna_binding()
    if err is not None or binding is None:
        return None, err
    return [binding["node"], binding["js"]], None


def _resolve_cmd(binary: str, npx_pkg: str) -> list[str]:
    """Return the argv prefix for a studio CLI.

    For ``kdna``, always resolves through ``kdna_native.resolve_cli()`` (never
    global PATH ``kdna`` or ``npx --yes``).
    """
    if isinstance(binary, str) and Path(binary).name.lower() in ("kdna", "kdna.exe"):
        binding = _native.resolve_cli()
        return [binding["node"], binding["js"]]
    if shutil.which(binary):
        return [binary]
    for candidate in (
        Path("/opt/homebrew/bin") / binary,
        Path("/usr/local/bin") / binary,
        Path.home() / ".local" / "bin" / binary,
    ):
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return [str(candidate)]
    # npx --yes fetches the studio package on demand for authoring tools.
    return ["npx", "--yes", npx_pkg]


_SCOPED_SEGMENT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


def _validate_studio_arg(field: str, value: Any) -> Optional[dict[str, Any]]:
    """Reject option injection, path traversal, path separators, or control chars in studio args.

    For ``field == "name"``, legal npm-style scoped names (``@<scope>/<pkg>`` with at most one
    ``/`` and two valid segments) are allowed while keeping all traversal and injection guards.
    """
    if not isinstance(value, str) or not value.strip():
        return {
            "ok": False,
            "error": "KDNA_ARGUMENT_INVALID",
            "field": field,
            "message": f"参数 `{field}` 必须为非空字符串",
        }
    if (
        value.startswith("-")
        or value.lstrip().startswith("-")
        or ".." in value
        or "\\" in value
        or "\x00" in value
        or value in (".", "..")
        or any(ord(ch) < 32 or ord(ch) == 127 for ch in value)
    ):
        return {
            "ok": False,
            "error": "KDNA_ARGUMENT_INVALID",
            "field": field,
            "message": (
                f"参数 `{field}` 包含非法字符：禁止以 '-' 开头，禁止包含 '..'、'\\'、"
                "空字节或控制字符"
            ),
        }
    if "/" in value:
        if field == "name" and value.startswith("@") and value.count("/") == 1:
            scope_with_at, pkg = value.split("/", 1)
            scope = scope_with_at[1:]
            if _SCOPED_SEGMENT_RE.fullmatch(scope) and _SCOPED_SEGMENT_RE.fullmatch(pkg):
                return None
        return {
            "ok": False,
            "error": "KDNA_ARGUMENT_INVALID",
            "field": field,
            "message": (
                f"参数 `{field}` 包含非法字符：禁止包含路径分隔符 '/'（仅 `name` 允许合法的 `@scope/pkg` 格式）"
            ),
        }
    return None


_UNPACK_UNSUPPORTED_CLI_VERSIONS = frozenset({_native.CLI_VERSION, _native.LEGACY_CLI_VERSION})


def _unpack_unsupported_error(cli_version: str) -> dict[str, Any]:
    return {
        "ok": False,
        "engine": "kdna-native",
        "error": "KDNA_UNPACK_UNSUPPORTED",
        "code": "KDNA_COMMAND_UNAVAILABLE",
        "cli_version": cli_version or _native.CLI_VERSION,
        "message": (
            f"受控原生 KDNA CLI（{cli_version or _native.CLI_VERSION}）不提供 `unpack` 子命令"
            "（直接解包原始容器字节不符合受控消费契约）。请改用 `kdna_inspect`、`kdna_validate`、"
            "`kdna_plan_load` 或 `kdna_load` 进行只读消费。"
        ),
        "alternatives": ["kdna_inspect", "kdna_validate", "kdna_plan_load", "kdna_load"],
    }


def _run(argv: list[str], cwd: Optional[str], timeout: int = _DEFAULT_TIMEOUT) -> dict[str, Any]:
    """Run a KDNA CLI command, returning a structured result dict.

    Never raises on a non-zero exit — the agent needs the CLI's own error text to recover
    (e.g. a validation failure is a normal, informative outcome, not a crash).
    """
    try:
        proc = subprocess.run(
            argv,
            capture_output=True,
            text=True,
            cwd=cwd,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": f"command timed out after {timeout}s", "argv": argv}
    except FileNotFoundError as exc:
        return {
            "ok": False,
            "error": (
                f"KDNA CLI not found ({exc}). Install it with "
                f"`npm install -g {_KDNA_CLI_PKG}` (and {_KDNA_STUDIO_PKG} for authoring), "
                "or ensure Node/npm is available for the npx fallback."
            ),
            "argv": argv,
        }

    stdout = (proc.stdout or "")[:_MAX_OUTPUT]
    stderr = (proc.stderr or "")[:_MAX_OUTPUT]
    result: dict[str, Any] = {
        "ok": proc.returncode == 0,
        "exit_code": proc.returncode,
        "stdout": stdout,
        "stderr": stderr.strip(),
    }
    # Many kdna commands emit JSON; surface a parsed copy when we can, for cleaner agent use.
    stripped = stdout.strip()
    if stripped.startswith("{") or stripped.startswith("["):
        try:
            result["json"] = json.loads(stripped)
        except json.JSONDecodeError:
            pass
    return result


def _abs(workspace: Optional[str], path: str) -> str:
    """Resolve a (possibly relative) asset path against the workspace root."""
    if not isinstance(path, str) or not path.strip() or "\x00" in path:
        raise ValueError("path must be a non-empty string without NUL bytes")
    if workspace is not None and (not isinstance(workspace, str) or "\x00" in workspace):
        raise ValueError("workspace must be a valid string without NUL bytes")
    p = Path(path).expanduser()
    if not p.is_absolute() and workspace:
        p = Path(workspace) / p
    return str(p.resolve())


# --------------------------------------------------------------------------- #
# Tool schemas (OpenAI function format) — one block per exposed tool.
# --------------------------------------------------------------------------- #

_INSPECT_SCHEMA = {
    "type": "function",
    "function": {
        "name": "kdna_inspect",
        "description": (
            "Inspect a .kdna judgment-asset container: manifest identity, version/lineage, "
            "access mode, and entry inventory — without loading the judgment. Read-only. "
            "Use it first to see what an asset is before deciding to validate or load it."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "asset": {"type": "string", "description": "Path to the .kdna file."},
            },
            "required": ["asset"],
        },
    },
}

_VALIDATE_SCHEMA = {
    "type": "function",
    "function": {
        "name": "kdna_validate",
        "description": (
            "Validate a .kdna asset's structure, integrity (digests), provenance and "
            "authorization facts against the KDNA Core contract. With runtime=True it also "
            "checks the runtime loading contract. Read-only. Note: passing validation means "
            "the asset is well-formed — it is NOT a judgment of content quality or correctness."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "asset": {"type": "string", "description": "Path to the .kdna file."},
                "runtime": {
                    "type": "boolean",
                    "description": "Also verify the runtime loading contract (default false).",
                },
            },
            "required": ["asset"],
        },
    },
}

_PLAN_LOAD_SCHEMA = {
    "type": "function",
    "function": {
        "name": "kdna_plan_load",
        "description": (
            "Produce the LoadPlan for a .kdna asset as JSON: the load profiles available, "
            "decryption/authorization requirements, token hints, and compatibility notes. "
            "This is the mandatory step before load in the compatible consumption contract "
            "(inspect → plan-load → load). Read-only."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "asset": {"type": "string", "description": "Path to the .kdna file."},
            },
            "required": ["asset"],
        },
    },
}

_LOAD_SCHEMA = {
    "type": "function",
    "function": {
        "name": "kdna_load",
        "description": (
            "Load/project a .kdna asset through the official loader and return its Runtime "
            "Capsule (the structured judgment projection an Agent/Host consumes). Fails closed "
            "for remote/licensed assets lacking authorization. Always run kdna_plan_load first. "
            "Output is the projected capsule (JSON or prompt text) — never raw payload bytes."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "asset": {"type": "string", "description": "Path to the .kdna file."},
                "profile": {
                    "type": "string",
                    "description": "Load profile, e.g. 'compact' or 'full' (default compact).",
                },
                "as_format": {
                    "type": "string",
                    "enum": ["json", "prompt"],
                    "description": "Projection format (default json).",
                },
            },
            "required": ["asset"],
        },
    },
}

_PACK_SCHEMA = {
    "type": "function",
    "function": {
        "name": "kdna_pack",
        "description": (
            "Pack an authoring source directory (manifest + payload + optional attachments) "
            "into a single portable .kdna container. Writes the output file. Requires approval."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "source_dir": {"type": "string", "description": "Authoring source directory."},
                "out": {"type": "string", "description": "Output .kdna file path."},
            },
            "required": ["source_dir", "out"],
        },
    },
}

_UNPACK_SCHEMA = {
    "type": "function",
    "function": {
        "name": "kdna_unpack",
        "description": (
            "Unpack a .kdna container into a directory to view its manifest and entries. "
            "Writes files to the destination. Requires approval."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "asset": {"type": "string", "description": "Path to the .kdna file."},
                "dest_dir": {"type": "string", "description": "Destination directory."},
            },
            "required": ["asset", "dest_dir"],
        },
    },
}

_STUDIO_CREATE_SCHEMA = {
    "type": "function",
    "function": {
        "name": "kdna_studio_create",
        "description": (
            "Create a new KDNA Studio authoring project for a judgment domain. Writes a project "
            "directory. Requires approval. Follow up with kdna_studio_card_add and "
            "kdna_studio_export to produce a .kdna file."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "domain": {"type": "string", "description": "Project directory name."},
                "name": {
                    "type": "string",
                    "description": "Scoped asset name, e.g. '@yourscope/my-domain'.",
                },
            },
            "required": ["domain"],
        },
    },
}

_STUDIO_EXPORT_SCHEMA = {
    "type": "function",
    "function": {
        "name": "kdna_studio_export",
        "description": (
            "Export a KDNA Studio authoring project to a .kdna file. Writes the output file. "
            "Requires approval. Validate the result with kdna_validate + kdna_plan_load."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "domain": {"type": "string", "description": "Project directory name."},
                "out": {"type": "string", "description": "Output .kdna file path."},
            },
            "required": ["domain", "out"],
        },
    },
}


_CREATE_SCHEMA = {
    "type": "function",
    "function": {
        "name": "kdna_create",
        "description": (
            "Create a new .kdna judgment asset from structured inputs. Builds a schema-compliant "
            "manifest + CBOR payload, packs them into a deterministic container, then validates "
            "through the five-gate pipeline. You provide the semantic judgment content (axioms, "
            "boundaries, highest_question, etc.); all container mechanics are handled internally. "
            "At minimum, provide asset_id, title, and at least one axiom. Writes the output file. "
            "Requires approval."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "asset_id": {
                    "type": "string",
                    "description": "Identifier with namespace prefix, e.g. 'kdna:my-scope:code-review'.",
                },
                "title": {
                    "type": "string",
                    "description": "Short human-readable title for the asset.",
                },
                "version": {
                    "type": "string",
                    "description": "Semver version string (default '0.1.0').",
                },
                "axioms": {
                    "type": "array",
                    "items": {
                        "oneOf": [
                            {"type": "string"},
                            {
                                "type": "object",
                                "properties": {
                                    "one_sentence": {"type": "string"},
                                    "full_statement": {"type": "string"},
                                    "applies_when": {"type": "array", "items": {"type": "string"}},
                                    "does_not_apply_when": {"type": "array", "items": {"type": "string"}},
                                },
                            },
                        ],
                    },
                    "description": "Core judgment statements (at least one required). Each is a string or an object with one_sentence/full_statement and optional applicability conditions.",
                },
                "highest_question": {
                    "type": "string",
                    "description": "The single most important question this judgment system answers.",
                },
                "boundaries": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Explicit out-of-scope statements.",
                },
                "worldview": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Scoped assumptions used at qualitative judgment forks.",
                },
                "value_order": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Ordered qualitative priorities, highest first.",
                },
                "judgment_role": {
                    "type": "object",
                    "properties": {
                        "acts_as": {"type": "string"},
                        "does_not_act_as": {"type": "string"},
                        "responsibility": {"type": "string"},
                    },
                    "description": "The authority this asset exercises and responsibilities outside it.",
                },
                "summary": {"type": "string", "description": "One-line summary for discovery."},
                "description": {"type": "string", "description": "Longer description of the asset."},
                "language": {"type": "string", "description": "BCP-47 language tag (default 'en')."},
                "keywords": {"type": "array", "items": {"type": "string"}, "description": "Discovery keywords."},
                "out": {"type": "string", "description": "Output .kdna file path (default: derived from asset_id)."},
            },
            "required": ["asset_id", "title", "axioms"],
        },
    },
}


def kdna_tools(workspace: Optional[str] = None) -> list:
    """Build the KDNA tool set, closing over the session workspace for path resolution."""

    ws = str(Path(workspace).resolve()) if workspace else None

    # ---- consumption (read-only, Python Core first) ---------------------- #

    def kdna_inspect(asset: str) -> dict[str, Any]:
        return _core.inspect(asset, workspace=ws)

    def kdna_validate(asset: str, runtime: bool = False) -> dict[str, Any]:
        return _core.validate(asset, runtime=runtime, workspace=ws)

    def kdna_plan_load(asset: str) -> dict[str, Any]:
        return _core.plan_load(asset, workspace=ws)

    def kdna_load(asset: str, profile: str = "compact", as_format: str = "json") -> dict[str, Any]:
        return _core.load(asset, profile=profile or "compact", workspace=ws)

    # ---- authoring / packaging (writes → approval-gated) ------------------ #

    def kdna_pack(source_dir: str, out: str) -> dict[str, Any]:
        return _core.pack(source_dir, out, workspace=ws)

    def kdna_unpack(asset: str, dest_dir: str) -> dict[str, Any]:
        try:
            abs_asset = _abs(ws, asset)
            abs_dest = _abs(ws, dest_dir)
        except (ValueError, OSError) as exc:
            return {"ok": False, "error": "KDNA_PATH_INVALID", "message": f"无效路径：{exc}"}
        binding, err = _resolve_native_kdna_binding()
        if err is not None or binding is None:
            return err or {"ok": False, "error": "KDNA_CLI_UNAVAILABLE"}
        cli_ver = str(binding.get("cli_version") or "")
        if cli_ver in _UNPACK_UNSUPPORTED_CLI_VERSIONS:
            return _unpack_unsupported_error(cli_ver)
        res = _run([binding["node"], binding["js"], "unpack", abs_asset, abs_dest], cwd=ws)
        payload = res.get("json")
        if (
            not res.get("ok")
            and isinstance(payload, dict)
            and payload.get("code") == "KDNA_COMMAND_UNAVAILABLE"
        ):
            return _unpack_unsupported_error(cli_ver)
        return res

    def kdna_studio_create(domain: str, name: Optional[str] = None) -> dict[str, Any]:
        domain_err = _validate_studio_arg("domain", domain)
        if domain_err is not None:
            return domain_err
        if name is not None:
            name_err = _validate_studio_arg("name", name)
            if name_err is not None:
                return name_err
        cmd = _resolve_cmd("kdna-studio", _KDNA_STUDIO_PKG)
        argv = [*cmd, "create", domain]
        if name is not None:
            argv += ["--name", name]
        return _run(argv, cwd=ws)

    def kdna_studio_export(domain: str, out: str) -> dict[str, Any]:
        domain_err = _validate_studio_arg("domain", domain)
        if domain_err is not None:
            return domain_err
        try:
            abs_out = _abs(ws, out)
        except (ValueError, OSError) as exc:
            return {"ok": False, "error": "KDNA_PATH_INVALID", "message": f"无效输出路径：{exc}"}
        if ws:
            ws_root = Path(ws).resolve()
            out_path = Path(abs_out)
            if not out_path.is_relative_to(ws_root) or out_path == ws_root:
                return {
                    "ok": False,
                    "error": "KDNA_PATH_OUTSIDE_WORKSPACE",
                    "message": "导出目标路径必须位于当前工作区内",
                }
        from ..memory.privacy import privacy_blocked

        blocked = privacy_blocked(domain)
        if blocked:
            return blocked
        cmd = _resolve_cmd("kdna-studio", _KDNA_STUDIO_PKG)
        return _run([*cmd, "export", domain, "--out", abs_out], cwd=ws)

    def kdna_create(
        asset_id: str,
        title: str,
        axioms: list,
        version: str = "0.1.0",
        highest_question: Optional[str] = None,
        boundaries: Optional[list] = None,
        worldview: Optional[list] = None,
        value_order: Optional[list] = None,
        judgment_role: Optional[dict] = None,
        summary: Optional[str] = None,
        description: Optional[str] = None,
        language: str = "en",
        keywords: Optional[list] = None,
        out: Optional[str] = None,
    ) -> dict[str, Any]:
        from ..memory.privacy import privacy_blocked

        blocked = privacy_blocked(asset_id)
        if blocked:
            return blocked
        return _core.create(
            asset_id=asset_id,
            title=title,
            version=version,
            axioms=axioms,
            highest_question=highest_question,
            boundaries=boundaries,
            worldview=worldview,
            value_order=value_order,
            judgment_role=judgment_role,
            summary=summary,
            description=description,
            language=language,
            keywords=keywords,
            out=out,
            workspace=ws,
        )

    # ---- annotate each tool for the registry ------------------------------ #
    def _annotate(func, schema, category, risk, approval, caps):
        func.__doc__ = schema["function"]["description"]
        func.__aisuite_tool_metadata__ = ai.ToolMetadata(
            name=schema["function"]["name"],
            category=category,
            risk_level=risk,
            capabilities=caps,
            requires_approval=approval,
        )
        func.__coworker_schema__ = schema
        return func

    read_caps = ["kdna", "judgment-assets"]
    write_caps = ["kdna", "judgment-assets", "filesystem"]

    return [
        _annotate(kdna_inspect, _INSPECT_SCHEMA, "kdna", "low", False, read_caps),
        _annotate(kdna_validate, _VALIDATE_SCHEMA, "kdna", "low", False, read_caps),
        _annotate(kdna_plan_load, _PLAN_LOAD_SCHEMA, "kdna", "low", False, read_caps),
        _annotate(kdna_load, _LOAD_SCHEMA, "kdna", "low", False, read_caps),
        _annotate(kdna_create, _CREATE_SCHEMA, "kdna", "medium", True, write_caps),
        _annotate(kdna_pack, _PACK_SCHEMA, "kdna", "medium", True, write_caps),
        _annotate(kdna_unpack, _UNPACK_SCHEMA, "kdna", "medium", True, write_caps),
        _annotate(kdna_studio_create, _STUDIO_CREATE_SCHEMA, "kdna", "medium", True, write_caps),
        _annotate(kdna_studio_export, _STUDIO_EXPORT_SCHEMA, "kdna", "medium", True, write_caps),
    ]


_LIBRARY_SEARCH_SCHEMA = {
    "type": "function",
    "function": {
        "name": "kdna_library_search",
        "description": (
            "Search the user's confirmed local KDNA judgment library (enabled, non-protected assets). "
            "Read-only. Use this in Auto judgment mode to discover whether relevant confirmed judgment "
            "assets exist for the current task before calling kdna_library_load."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "Keywords or task summary to rank confirmed local judgment assets.",
                },
                "domain": {
                    "type": "string",
                    "description": "Optional domain filter.",
                },
                "limit": {
                    "type": "integer",
                    "description": "Maximum number of confirmed assets to return (default 10).",
                },
            },
        },
    },
}

_LIBRARY_LOAD_SCHEMA = {
    "type": "function",
    "function": {
        "name": "kdna_library_load",
        "description": (
            "Load a confirmed judgment asset from the user's local KDNA library through the official "
            "verified native read contract. Returns verified plain-language judgment statements, "
            "methods, boundaries, and applicability notes, and registers the loaded judgment for "
            "post-write deliverable verification and attribution."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "asset_id": {
                    "type": "string",
                    "description": "Asset identifier from the confirmed local library (e.g. from kdna_library_search or <kdna-auto-discovery>).",
                },
                "asset_version": {
                    "type": "string",
                    "description": "Optional exact asset version; defaults to the latest enabled version.",
                },
                "judgment_ids": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Optional subset of judgment IDs to load; omit to load all judgments in the asset.",
                },
            },
            "required": ["asset_id"],
        },
    },
}


def kdna_library_tools(
    library_resolver: Any,
    *,
    engine_resolver: Any = None,
) -> list:
    """First-class read-only tools for discovering and loading confirmed local KDNA library assets."""

    def _disabled_in_pure_llm_mode() -> Optional[dict[str, Any]]:
        if engine_resolver is None:
            return None
        try:
            eng = engine_resolver()
        except Exception:
            return None
        if getattr(eng, "_work_judgment_mode", None) == "none":
            return {
                "ok": False,
                "code": "KDNA_DISABLED_BY_USER",
                "message": (
                    "This task is explicitly running in Custom pure-LLM mode with no judgment assets. "
                    "Do not load KDNA assets; answer directly from the model and task materials."
                ),
            }
        return None

    def kdna_library_search(
        query: str = "",
        domain: str = "",
        limit: int = 10,
    ) -> dict[str, Any]:
        blocked = _disabled_in_pure_llm_mode()
        if blocked is not None:
            return blocked
        from ..task_judgment import confirmed_library_assets

        lib = library_resolver()
        confirmed = confirmed_library_assets(lib)
        if not confirmed:
            return {"ok": True, "count": 0, "assets": []}
        max_rows = max(1, min(int(limit or 10), 25))
        confirmed_keys = {(e.get("asset_id"), e.get("version")) for e in confirmed}
        rows: list[dict[str, Any]] = []
        if (query or "").strip() or (domain or "").strip():
            ranked = lib.search(
                q=(query or "").strip(),
                domain=(domain or "").strip() or None,
                limit=max_rows,
                include_disabled=False,
            )
            rows = [r for r in ranked if (r.get("asset_id"), r.get("version")) in confirmed_keys]
        if not rows and not (domain or "").strip():
            rows = confirmed[:max_rows]
        return {
            "ok": True,
            "count": len(rows),
            "assets": [
                {
                    "asset_id": r.get("asset_id"),
                    "version": r.get("version"),
                    "title": r.get("title") or r.get("asset_id"),
                    "summary": r.get("summary") or "",
                    "domain": r.get("domain") or "",
                    "keywords": list(r.get("keywords") or []),
                }
                for r in rows[:max_rows]
            ],
        }

    def kdna_library_load(
        asset_id: str,
        asset_version: str = "",
        judgment_ids: Optional[list[str]] = None,
    ) -> dict[str, Any]:
        blocked = _disabled_in_pure_llm_mode()
        if blocked is not None:
            return blocked
        from ..task_judgment import KdnaTaskBindingError, load_library_asset_for_auto

        lib = library_resolver()
        try:
            binding, context = load_library_asset_for_auto(
                lib,
                asset_id=asset_id,
                asset_version=asset_version,
                judgment_ids=judgment_ids,
            )
        except KdnaTaskBindingError as exc:
            return exc.as_dict()

        if engine_resolver is not None:
            try:
                eng = engine_resolver()
                recorder = getattr(eng, "record_auto_judgment_load", None)
                if callable(recorder):
                    recorder(binding, context)
            except Exception:
                pass

        return {
            "ok": True,
            "asset_id": binding["asset"]["asset_id"],
            "asset_version": binding["asset"]["version"],
            "title": binding["asset"].get("title") or binding["asset"]["asset_id"],
            "judgment_ids": list(binding["selection"]["judgment_ids"]),
            "rendered_context": context["block"],
        }

    def _annotate(func, schema):
        func.__doc__ = schema["function"]["description"]
        func.__aisuite_tool_metadata__ = ai.ToolMetadata(
            name=schema["function"]["name"],
            category="kdna",
            risk_level="low",
            capabilities=["kdna", "judgment-assets"],
            requires_approval=False,
        )
        func.__coworker_schema__ = schema
        return func

    return [
        _annotate(kdna_library_search, _LIBRARY_SEARCH_SCHEMA),
        _annotate(kdna_library_load, _LIBRARY_LOAD_SCHEMA),
    ]
