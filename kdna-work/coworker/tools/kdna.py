"""kdna tools — first-class Container 0.6.0 KDNA judgment-asset lifecycle for the agent.

KDNA (github.com/aikdna/kdna) is an open judgment-asset container and protocol. A `.kdna`
file is a single portable Container 0.6.0 archive holding a public manifest (`kdna.json`),
a structured judgment payload, integrity digests, and — per exact-version contract —
optional offline AEAD encryption, signatures, provenance, and lineage.

These tools let the agent drive the full Container 0.6.0 lifecycle through natural language:

    inspect -> validate -> plan-load -> load / review / diff          (read-only consumption)
    create (kdna.draft/1) -> revise (source-open / source-pack)       (native 0.6.0 authoring)

All native KDNA operations resolve exclusively through the pinned official
``@aikdna/kdna-cli@0.47.4`` runtime (``kdna_native``, ``kdna_authoring``,
``kdna_revision``, ``kdna_core``) — never via global PATH probes, ``npx --yes``,
or retired ``kdna-studio`` binaries.

Risk model:
  * read-only surfaces (inspect / validate / plan-load / load / diff / review) -> low, no approval
  * filesystem/library writes (create / revise / pack / unpack)                -> medium, approval-gated
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Optional

from coworker.tools import schema as ai

from . import kdna_authoring as _authoring
from . import kdna_core as _core
from . import kdna_native as _native
from . import kdna_revision as _revision

# Authoritative pinned npm package backing native Container 0.6.0 operations.
# Resolved exclusively via ``kdna_native.resolve_cli()`` (never PATH or npx).
_KDNA_CLI_PKG = _native.CLI_PACKAGE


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
            "`kdna_plan_load`、`kdna_load` 或 `kdna_review` 进行只读消费。"
        ),
        "alternatives": ["kdna_inspect", "kdna_validate", "kdna_plan_load", "kdna_load", "kdna_review"],
    }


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
            "access mode, and entry inventory — without loading judgment bodies. Read-only. "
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
            "Validate a .kdna asset's structure, integrity (digests), provenance, and "
            "authorization facts against the KDNA 0.6.0 contract. With runtime=True it also "
            "runs system-level checks (--system). Read-only. Note: passing validation means "
            "the asset is well-formed — it is NOT a judgment of content quality or correctness."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "asset": {"type": "string", "description": "Path to the .kdna file."},
                "runtime": {
                    "type": "boolean",
                    "description": "Also run system-level integrity checks (default false).",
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
            "(inspect -> plan-load -> load). Read-only."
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
            "Load/project a .kdna asset through the official Container 0.6.0 loader and return its "
            "structured judgment projection. Fails closed for protected assets lacking authorization. "
            "Always run kdna_plan_load first. Output is the projected capsule — never raw payload bytes."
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

_DIFF_SCHEMA = {
    "type": "function",
    "function": {
        "name": "kdna_diff",
        "description": (
            "Compare two Container 0.6.0 .kdna assets via the pinned native CLI (`kdna diff`): "
            "identity, digests, added/removed/changed judgments, conditions, relationships, and "
            "downstream affected judgments. Read-only."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "left": {"type": "string", "description": "Path to the baseline .kdna file."},
                "right": {"type": "string", "description": "Path to the updated .kdna file."},
                "verbose": {
                    "type": "boolean",
                    "description": "Include full IR edge detail (default false).",
                },
            },
            "required": ["left", "right"],
        },
    },
}

_REVIEW_SCHEMA = {
    "type": "function",
    "function": {
        "name": "kdna_review",
        "description": (
            "Render a complete one-page author review sheet for a Container 0.6.0 .kdna asset "
            "via the pinned native CLI (`kdna review --allow-read`). Read-only."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "asset": {"type": "string", "description": "Path to the .kdna file."},
                "format": {
                    "type": "string",
                    "enum": ["markdown", "human", "json"],
                    "description": "Review output format (default markdown).",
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
            "Pack an authoring source directory into a .kdna container. Writes the output file. "
            "Requires approval."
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
            "Unsupported on the controlled native Container 0.6.0 CLI; returns a structured "
            "explanation and read-only alternatives (kdna_inspect / kdna_validate / kdna_load / "
            "kdna_review). Requires approval."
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

_CREATE_SCHEMA = {
    "type": "function",
    "function": {
        "name": "kdna_create",
        "description": (
            "Create a new Container 0.6.0 .kdna judgment asset via the official `kdna.draft/1` "
            "contract and pinned `@aikdna/kdna-cli@0.47.4` (`kdna create --draft`). Never overwrites "
            "existing files. Provide `asset_id`, `title`, and at least one structured judgment. "
            "Writes a new .kdna file (to `out` inside the workspace, or installs into the local "
            "library when `out` is omitted). Requires approval."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "asset_id": {
                    "type": "string",
                    "description": "Lowercase slug identifier (e.g. 'code-review-standards' or 'asset:code-review-standards').",
                },
                "title": {
                    "type": "string",
                    "description": "Short human-readable title for the asset.",
                },
                "judgments": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "id": {"type": "string"},
                            "focus": {"type": "string"},
                            "statement": {"type": "string"},
                            "applies_when": {"type": "string"},
                            "form": {"type": "string", "enum": ["conclusion", "rule"]},
                            "formation_rule": {},
                            "answer_kind": {"type": "string"},
                            "answer_other": {},
                            "method": {},
                            "boundaries": {"type": "string"},
                            "exceptions": {"type": "array", "items": {"type": "object"}},
                            "misuse": {"type": "array", "items": {"type": "string"}},
                            "reasons": {
                                "type": "array",
                                "items": {
                                    "anyOf": [
                                        {"type": "string"},
                                        {
                                            "type": "object",
                                            "properties": {
                                                "statement": {"type": "string"},
                                                "role": {"type": "string", "enum": sorted(_authoring.REASON_ROLES)},
                                            },
                                            "required": ["statement"],
                                        },
                                    ],
                                },
                            },
                            "source_refs": {"type": "array", "items": {"type": "string"}},
                            "example": {"type": "object"},
                        },
                        "required": ["id", "focus", "statement", "applies_when"],
                    },
                    "description": "Structured Container 0.6.0 judgments (at least one required).",
                },
                "summary": {"type": "string", "description": "One-sentence summary for discovery."},
                "scope": {"type": "string", "description": "Asset scope statement (what it covers and excludes)."},
                "highest_question": {"type": "string", "description": "The central question this judgment system answers."},
                "version": {"type": "string", "description": "Semantic version MAJOR.MINOR.PATCH (default '0.1.0')."},
                "language": {"type": "string", "description": "BCP-47 language tag (default 'en')."},
                "asset_type": {
                    "type": "string",
                    "enum": sorted(_authoring.ASSET_TYPES),
                    "description": "Official Core asset_type enum (default 'domain').",
                },
                "creator": {"type": "string", "description": "Creator display name (default 'Author')."},
                "boundaries": {"type": "string", "description": "Asset-level out-of-scope or limit statement."},
                "exceptions": {"type": "array", "items": {"type": "object"}, "description": "Asset-level conditional exceptions."},
                "misuse": {"type": "array", "items": {"type": "string"}, "description": "Asset-level misuse warnings."},
                "worldview": {"type": "array", "items": {"type": "string"}, "description": "Shared worldview assumptions."},
                "value_order": {"type": "array", "items": {"type": "string"}, "description": "Ordered priority values, highest first."},
                "sources": {"type": "array", "items": {"type": "object"}, "description": "Structured external sources referenced by source_refs."},
                "sections": {"type": "array", "items": {"type": "object"}, "description": "Optional reading sections (kdna.reading-sections/1)."},
                "relationships": {"type": "array", "items": {"type": "object"}, "description": "Relationships between judgments (support/complement/qualify/conflict)."},
                "keywords": {"type": "array", "items": {"type": "string"}, "description": "Discovery keywords."},
                "description": {"type": "string", "description": "Longer asset description."},
                "license": {"type": "object", "description": "Optional license object {identifier, uri?}."},
                "lineage": {"type": "array", "items": {"type": "object"}, "description": "Optional lineage entries."},
                "out": {"type": "string", "description": "Optional output .kdna path inside workspace; omit to install into local library."},
            },
            "required": ["asset_id", "title", "judgments"],
        },
    },
}

_REVISE_SCHEMA = {
    "type": "function",
    "function": {
        "name": "kdna_revise",
        "description": (
            "Create a new immutable Container 0.6.0 revision of an installed library asset via "
            "the official native `source-open` / `source-pack` contract (`@aikdna/kdna-cli@0.47.4`). "
            "Never overwrites the base version. Requires approval."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "asset_id": {"type": "string", "description": "Installed library asset_id."},
                "base_version": {"type": "string", "description": "Exact installed base version to revise."},
                "draft": {
                    "type": "object",
                    "description": "Studio draft payload containing the new version, title, and updated/added issues.",
                },
                "language": {"type": "string", "description": "BCP-47 language tag (default 'en')."},
                "note": {"type": "string", "description": "Optional revision history summary note."},
            },
            "required": ["asset_id", "base_version", "draft"],
        },
    },
}


def kdna_tools(workspace: Optional[str] = None) -> list:
    """Build the KDNA tool set, closing over the session workspace for path resolution."""

    ws = str(Path(workspace).resolve()) if workspace else None

    # ---- consumption (read-only, pinned Container 0.6.0) ------------------ #

    def kdna_inspect(asset: str) -> dict[str, Any]:
        return _core.inspect(asset, workspace=ws)

    def kdna_validate(asset: str, runtime: bool = False) -> dict[str, Any]:
        return _core.validate(asset, runtime=runtime, workspace=ws)

    def kdna_plan_load(asset: str) -> dict[str, Any]:
        return _core.plan_load(asset, workspace=ws)

    def kdna_load(asset: str, profile: str = "compact", as_format: str = "json") -> dict[str, Any]:
        return _core.load(asset, profile=profile or "compact", workspace=ws)

    def kdna_diff(left: str, right: str, verbose: bool = False) -> dict[str, Any]:
        return _native.diff(left, right, verbose=bool(verbose), workspace=ws)

    def kdna_review(asset: str, format: str = "markdown") -> dict[str, Any]:
        return _native.review(asset, format=format or "markdown", workspace=ws)

    # ---- authoring / revision / packaging (writes -> approval-gated) ------ #

    def kdna_pack(source_dir: str, out: str) -> dict[str, Any]:
        return _core.pack(source_dir, out, workspace=ws)

    def kdna_unpack(asset: str, dest_dir: str) -> dict[str, Any]:
        try:
            _abs(ws, asset)
            _abs(ws, dest_dir)
        except (ValueError, OSError) as exc:
            return {"ok": False, "error": "KDNA_PATH_INVALID", "message": f"无效路径：{exc}"}
        binding, err = _resolve_native_kdna_binding()
        if err is not None or binding is None:
            return err or {"ok": False, "error": "KDNA_CLI_UNAVAILABLE"}
        return _unpack_unsupported_error(str(binding.get("cli_version") or _native.CLI_VERSION))

    def kdna_create(
        asset_id: str,
        title: str,
        judgments: list[dict[str, Any]],
        summary: Optional[str] = None,
        scope: Optional[str] = None,
        highest_question: Optional[str] = None,
        version: str = "0.1.0",
        language: str = "en",
        asset_type: str = "domain",
        creator: Optional[str] = None,
        boundaries: Optional[str] = None,
        exceptions: Optional[list[dict[str, Any]]] = None,
        misuse: Optional[list[str]] = None,
        worldview: Optional[list[str]] = None,
        value_order: Optional[list[str]] = None,
        sources: Optional[list[dict[str, Any]]] = None,
        sections: Optional[list[dict[str, Any]]] = None,
        relationships: Optional[list[dict[str, Any]]] = None,
        keywords: Optional[list[str]] = None,
        description: Optional[str] = None,
        license: Optional[dict[str, Any]] = None,
        lineage: Optional[list[dict[str, Any]]] = None,
        out: Optional[str] = None,
    ) -> dict[str, Any]:
        from ..memory.privacy import privacy_blocked

        blocked = privacy_blocked(asset_id)
        if blocked:
            return blocked

        if asset_type not in _authoring.ASSET_TYPES:
            return {
                "ok": False,
                "error": "KDNA_AUTHORING_ASSET_TYPE_INVALID",
                "message": f"asset_type must be one of {sorted(_authoring.ASSET_TYPES)}",
            }

        abs_out: Optional[str] = None
        if out is not None:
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
                        "message": "输出路径必须位于当前工作区内",
                    }

        if not isinstance(judgments, list) or not judgments:
            return {
                "ok": False,
                "error": "KDNA_AUTHORING_JUDGMENT_REQUIRED",
                "message": "judgments must contain at least one judgment",
            }

        raw_slug = asset_id[len("asset:") :] if asset_id.startswith("asset:") else asset_id
        slug = _authoring._slug(raw_slug, "asset")
        try:
            norm_ver, _ = _authoring.normalize_version(version)
        except _authoring.AuthoringError as exc:
            return exc.as_dict()

        summary_text = (summary or "").strip() or title.strip()
        first_focus = ""
        if isinstance(judgments[0], dict):
            first_focus = str(judgments[0].get("focus") or judgments[0].get("question") or "").strip()

        asset_block: dict[str, Any] = {
            "id": slug,
            "type": asset_type,
            "title": title.strip(),
            "summary": summary_text,
            "language": (language or "en").strip() or "en",
            "version": norm_ver,
        }
        if description and description.strip():
            asset_block["description"] = description.strip()
        if keywords:
            asset_block["keywords"] = [k.strip() for k in keywords if isinstance(k, str) and k.strip()]
        if license is not None:
            asset_block["license"] = license
        if lineage is not None:
            asset_block["lineage"] = lineage

        draft_doc: dict[str, Any] = {
            "format": _authoring.DRAFT_FORMAT,
            "asset": asset_block,
            "scope": (scope or "").strip() or summary_text,
            "actors": [{"id": "author", "name": (creator or "").strip() or "Author", "kind": "person"}],
            "highest_question": (highest_question or "").strip() or first_focus or title.strip(),
            "boundaries": (boundaries.strip() if isinstance(boundaries, str) and boundaries.strip() else None),
            "judgments": judgments,
        }
        if exceptions:
            draft_doc["exceptions"] = exceptions
        if misuse:
            draft_doc["misuse"] = misuse
        if worldview:
            draft_doc["worldview"] = worldview
        if value_order:
            draft_doc["value_order"] = value_order
        if sources:
            draft_doc["sources"] = sources
        if sections:
            draft_doc["sections"] = sections
        if relationships:
            draft_doc["relationships"] = relationships

        return _authoring.create_from_kdna_draft(
            draft_doc,
            install=abs_out is None,
            output_file=abs_out,
        )

    def kdna_revise(
        asset_id: str,
        base_version: str,
        draft: dict[str, Any],
        language: str = "en",
        note: Optional[str] = None,
    ) -> dict[str, Any]:
        from ..memory.privacy import privacy_blocked

        blocked = privacy_blocked(asset_id)
        if blocked:
            return blocked
        return _revision.revise_from_draft(
            draft,
            asset_id=asset_id,
            base_version=base_version,
            language=language or "en",
            note=note,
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
        _annotate(kdna_diff, _DIFF_SCHEMA, "kdna", "low", False, read_caps),
        _annotate(kdna_review, _REVIEW_SCHEMA, "kdna", "low", False, read_caps),
        _annotate(kdna_create, _CREATE_SCHEMA, "kdna", "medium", True, write_caps),
        _annotate(kdna_revise, _REVISE_SCHEMA, "kdna", "medium", True, write_caps),
        _annotate(kdna_pack, _PACK_SCHEMA, "kdna", "medium", True, write_caps),
        _annotate(kdna_unpack, _UNPACK_SCHEMA, "kdna", "medium", True, write_caps),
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

    def _auto_scope() -> dict[str, Any] | None:
        if engine_resolver is None:
            return None
        try:
            scope = getattr(engine_resolver(), "_work_auto_scope", None)
        except Exception:
            return None
        return scope if isinstance(scope, dict) else None

    def kdna_library_search(
        query: str = "",
        domain: str = "",
        limit: int = 10,
    ) -> dict[str, Any]:
        blocked = _disabled_in_pure_llm_mode()
        if blocked is not None:
            return blocked
        from ..task_judgment import confirmed_library_assets, route_auto_assets

        scope = _auto_scope()
        if scope is not None and scope["disabled"]:
            return {"ok": True, "count": 0, "assets": []}
        lib = library_resolver()
        max_rows = max(1, min(int(limit or 10), 25))
        rows: list[dict[str, Any]] = []
        if scope is not None:
            lookup = (query or domain or "").strip()
            if lookup:
                rows = [row for row in route_auto_assets(lib, lookup, max_preload=max_rows)["matched_entries"]
                        if (row.get("asset_id"), row.get("version")) not in scope["excluded"]
                        and (not domain or row.get("domain") == domain)]
            scope["available"].update((row["asset_id"], row["version"]) for row in rows)
        elif (query or "").strip() or (domain or "").strip():
            confirmed = confirmed_library_assets(lib)
            confirmed_keys = {(entry.get("asset_id"), entry.get("version")) for entry in confirmed}
            try:
                ranked = lib.search(
                    q=(query or "").strip(),
                    domain=(domain or "").strip() or None,
                    limit=max_rows,
                    include_disabled=False,
                    include_builtin=True,
                )
            except TypeError:
                ranked = lib.search(
                    q=(query or "").strip(),
                    domain=(domain or "").strip() or None,
                    limit=max_rows,
                    include_disabled=False,
                )
            rows = [r for r in ranked if (r.get("asset_id"), r.get("version")) in confirmed_keys]
            if not rows and not (domain or "").strip():
                rows = confirmed[:max_rows]
        else:
            rows = confirmed_library_assets(lib)[:max_rows]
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

        scope = _auto_scope()
        if scope is not None:
            versions = {version for aid, version in scope["available"] - scope["excluded"]
                        if aid == asset_id and (not asset_version or version == asset_version)}
            if scope["disabled"] or len(versions) != 1:
                return {"ok": False, "code": "KDNA_OUTSIDE_TASK_SCOPE",
                        "message": "Use a confirmed asset found for this request, or proceed with the supplied materials."}
            asset_version = versions.pop()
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
