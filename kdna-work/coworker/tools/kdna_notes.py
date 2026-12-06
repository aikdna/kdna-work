"""KDNA note-source tools: read judgment raw material from users' note apps.

Wave 7 (materials layer, first slice of the Studio port — see the internal
port-spec KDNAWORK-STUDIO-PORT-REQUIREMENTS-2026-08-03). A person's judgment
usually lives in their notes before it ever becomes a .kdna asset. This module
gives the agent *read-only* access to two mainstream note sources so the
creation flow (materials -> interview -> confirm -> export) can start from real
material instead of a blank form:

  - Obsidian: a vault is plain Markdown on disk, so direct filesystem access is
    the primary path — zero install, zero auth, works with the app closed. The
    official Obsidian CLI (1.12+) is optional and never required.
  - Feishu/Lark: wrapped through the official `lark-cli` binary
    (`docs +fetch`), with the same subprocess discipline as tools/kdna.py —
    never raises on non-zero exit, output capped, structured errors.

Red lines inherited from the project:
  - Read-only. Notes are *source material*; these tools never write back to a
    vault or a Feishu doc, so everything here is approval-free like the other
    read-only KDNA consumption tools.
  - Honest degradation: missing vault, missing CLI, or expired auth returns a
    structured error the agent can act on — never a fabricated empty result.
  - Privacy: note content stays local (Obsidian) or goes only through the
    user's own authenticated lark-cli session; nothing is uploaded elsewhere.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any, Optional

from coworker.tools import schema as ai

# Cap note content so a huge document can't flood the model context.
_MAX_OUTPUT = 12_000
_DEFAULT_TIMEOUT = 60
_MAX_NOTES_LISTED = 200
_MAX_SEARCH_HITS = 50

_LARK_CLI = "lark-cli"

# Directories inside an Obsidian vault that are app state, not notes.
_OBSIDIAN_IGNORED_DIRS = {".obsidian", ".trash", ".smart-env", ".git"}


# --------------------------------------------------------------------------- #
# Obsidian — pure filesystem logic (unit-testable without any Obsidian install)
# --------------------------------------------------------------------------- #

def _obsidian_config_path() -> Path:
    """Default location of Obsidian's vault registry on macOS."""
    return Path.home() / "Library" / "Application Support" / "obsidian" / "obsidian.json"


def discover_obsidian_vaults(config_path: Optional[str] = None) -> list[dict[str, Any]]:
    """Return registered Obsidian vaults: [{path, name, exists}].

    Reads Obsidian's own ``obsidian.json`` registry. A missing registry is not
    an error — it just means no vault has been registered on this machine.
    """
    cfg = Path(config_path).expanduser() if config_path else _obsidian_config_path()
    if not cfg.is_file():
        return []
    try:
        data = json.loads(cfg.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    vaults: list[dict[str, Any]] = []
    for entry in (data.get("vaults") or {}).values():
        raw = entry.get("path") if isinstance(entry, dict) else None
        if not raw:
            continue
        p = Path(raw).expanduser()
        vaults.append({"path": str(p), "name": p.name, "exists": p.is_dir()})
    return vaults


def _resolve_vault(vault: str) -> tuple[Optional[Path], Optional[dict[str, Any]]]:
    """Resolve a vault argument to a directory, or return a structured error."""
    p = Path(vault).expanduser()
    if not p.is_dir():
        return None, {
            "ok": False,
            "error": (
                f"Obsidian vault not found: {vault}. Pass the vault's folder path "
                "(kdna_notes_obsidian_vaults lists registered vaults)."
            ),
        }
    return p.resolve(), None


def _resolve_note(vault_dir: Path, note_path: str) -> tuple[Optional[Path], Optional[dict[str, Any]]]:
    """Resolve a note path strictly inside the vault (no traversal)."""
    candidate = (vault_dir / note_path).resolve()
    if vault_dir not in candidate.parents and candidate != vault_dir:
        return None, {"ok": False, "error": f"note path escapes the vault: {note_path}"}
    if candidate.suffix == "":
        candidate = candidate.with_suffix(".md")
    if not candidate.is_file():
        return None, {"ok": False, "error": f"note not found: {note_path}"}
    return candidate, None


def list_markdown_notes(
    vault_dir: Path, folder: Optional[str] = None, limit: int = _MAX_NOTES_LISTED
) -> list[dict[str, Any]]:
    """List Markdown notes under a vault folder, newest-modified first."""
    vault_dir = vault_dir.expanduser().resolve()
    root = vault_dir
    if folder:
        root, err = _resolve_note_dir(vault_dir, folder)
        if err is not None:
            return []
    notes: list[dict[str, Any]] = []
    for p in sorted(root.rglob("*.md")):
        if any(part in _OBSIDIAN_IGNORED_DIRS for part in p.parts):
            continue
        try:
            stat = p.stat()
        except OSError:
            continue
        notes.append(
            {
                "path": str(p.relative_to(vault_dir)),
                "size": stat.st_size,
                "modified": int(stat.st_mtime),
            }
        )
        if len(notes) >= limit:
            break
    notes.sort(key=lambda n: n["modified"], reverse=True)
    return notes


def _resolve_note_dir(vault_dir: Path, folder: str) -> tuple[Path, Optional[dict[str, Any]]]:
    candidate = (vault_dir / folder).resolve()
    if vault_dir not in candidate.parents and candidate != vault_dir:
        return vault_dir, {"ok": False, "error": f"folder escapes the vault: {folder}"}
    if not candidate.is_dir():
        return vault_dir, {"ok": False, "error": f"folder not found: {folder}"}
    return candidate, None


def search_notes(
    vault_dir: Path, query: str, limit: int = _MAX_SEARCH_HITS, max_file_bytes: int = 1_000_000
) -> list[dict[str, Any]]:
    """Case-insensitive substring search across vault Markdown files.

    Returns [{path, matches: [{line, text}]}]. Deliberately simple (stdlib
    only) — judgment extraction cares about recall of candidate material, not
    regex power; the agent can always read the full note afterwards.
    """
    needle = query.strip().lower()
    if not needle:
        return []
    hits: list[dict[str, Any]] = []
    for p in sorted(vault_dir.rglob("*.md")):
        if any(part in _OBSIDIAN_IGNORED_DIRS for part in p.parts):
            continue
        try:
            if p.stat().st_size > max_file_bytes:
                continue
            text = p.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        matches = [
            {"line": i, "text": line.strip()[:300]}
            for i, line in enumerate(text.splitlines(), start=1)
            if needle in line.lower()
        ][:5]
        if matches:
            hits.append({"path": str(p.relative_to(vault_dir)), "matches": matches})
        if len(hits) >= limit:
            break
    return hits


def read_note(vault_dir: Path, note_path: str, max_bytes: int = _MAX_OUTPUT) -> dict[str, Any]:
    """Read one note, capped at max_bytes, with an explicit truncation flag."""
    vault_dir = vault_dir.expanduser().resolve()
    candidate, err = _resolve_note(vault_dir, note_path)
    if err is not None:
        return err
    assert candidate is not None
    try:
        raw = candidate.read_bytes()[: max_bytes + 1]
    except OSError as exc:
        return {"ok": False, "error": f"could not read note: {exc}"}
    truncated = len(raw) > max_bytes
    return {
        "ok": True,
        "path": str(candidate.relative_to(vault_dir)),
        "content": raw[:max_bytes].decode("utf-8", errors="replace"),
        "truncated": truncated,
    }


# --------------------------------------------------------------------------- #
# Feishu/Lark — official lark-cli subprocess wrapper (read-only)
# --------------------------------------------------------------------------- #

def _run_lark(argv: list[str], timeout: int = _DEFAULT_TIMEOUT) -> dict[str, Any]:
    """Run a lark-cli command, returning a structured result dict. Never raises."""
    if not shutil.which(_LARK_CLI):
        return {
            "ok": False,
            "error": (
                "lark-cli not found on PATH. Install the official Feishu/Lark CLI "
                "(`npm install -g @larksuite/cli`), then run `lark-cli auth login`."
            ),
            "argv": argv,
        }
    try:
        proc = subprocess.run(
            [_LARK_CLI, *argv],
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": f"lark-cli timed out after {timeout}s", "argv": argv}
    except OSError as exc:
        return {"ok": False, "error": f"could not run lark-cli: {exc}", "argv": argv}
    stdout = (proc.stdout or "")[:_MAX_OUTPUT]
    result: dict[str, Any] = {
        "ok": proc.returncode == 0,
        "exit_code": proc.returncode,
        "stdout": stdout,
        "stderr": (proc.stderr or "")[:_MAX_OUTPUT].strip(),
    }
    stripped = stdout.strip()
    if stripped.startswith("{") or stripped.startswith("["):
        try:
            result["json"] = json.loads(stripped)
        except json.JSONDecodeError:
            pass
    return result


def feishu_status() -> dict[str, Any]:
    """Report lark-cli availability and (best-effort) auth state."""
    if not shutil.which(_LARK_CLI):
        return {
            "ok": False,
            "installed": False,
            "error": (
                "lark-cli not found on PATH. Install with `npm install -g @larksuite/cli`."
            ),
        }
    auth = _run_lark(["auth", "status", "--format", "json"], timeout=30)
    return {"ok": True, "installed": True, "auth": auth}


def feishu_fetch_doc(doc: str, doc_format: str = "markdown") -> dict[str, Any]:
    """Fetch a Feishu doc/wiki as Markdown via `lark-cli docs +fetch`.

    ``doc`` accepts a full URL or a document token (docx/wiki), per lark-cli.
    """
    if doc_format not in ("markdown", "xml"):
        return {"ok": False, "error": f"unsupported doc_format: {doc_format}"}
    return _run_lark(
        ["docs", "+fetch", "--doc", doc, "--doc-format", doc_format, "--format", "json"]
    )


def feishu_search_docs(query: str, limit: int = 15) -> dict[str, Any]:
    """Search the user's Feishu docs/wiki via `lark-cli drive +search`.

    Command shape verified on-machine against lark-cli 1.0.81
    (`drive +search --help`, risk: read). The server rejects queries longer
    than 30 Unicode code points, so we truncate rather than fail.
    """
    q = query.strip()
    if not q:
        return {"ok": False, "error": "empty_query", "note": "搜索关键词为空。"}
    page_size = max(1, min(int(limit), 20))
    return _run_lark(
        ["drive", "+search", "--query", q[:30], "--page-size", str(page_size), "--format", "json"]
    )


# --------------------------------------------------------------------------- #
# Agent tool factory
# --------------------------------------------------------------------------- #

_OBSIDIAN_VAULTS_SCHEMA = {
    "type": "function",
    "function": {
        "name": "kdna_notes_obsidian_vaults",
        "description": (
            "List the Obsidian vaults registered on this machine (path, name, whether the "
            "folder still exists). Read-only. Use this first to discover where the user's "
            "notes live before listing, searching, or reading them."
        ),
        "parameters": {"type": "object", "properties": {}},
    },
}

_OBSIDIAN_LIST_SCHEMA = {
    "type": "function",
    "function": {
        "name": "kdna_notes_obsidian_list",
        "description": (
            "List Markdown notes in an Obsidian vault (newest-modified first, with size and "
            "mtime). Read-only. Use it to survey candidate source material for judgment "
            "extraction before reading individual notes."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "vault": {"type": "string", "description": "Vault folder path (see kdna_notes_obsidian_vaults)."},
                "folder": {"type": "string", "description": "Optional subfolder inside the vault."},
                "limit": {"type": "integer", "description": f"Max notes to return (default {_MAX_NOTES_LISTED})."},
            },
            "required": ["vault"],
        },
    },
}

_OBSIDIAN_SEARCH_SCHEMA = {
    "type": "function",
    "function": {
        "name": "kdna_notes_obsidian_search",
        "description": (
            "Case-insensitive text search across an Obsidian vault's Markdown notes. "
            "Returns matching files with matching line snippets. Read-only. Use it to find "
            "notes relevant to the judgment the user wants to capture."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "vault": {"type": "string", "description": "Vault folder path."},
                "query": {"type": "string", "description": "Plain text to search for (case-insensitive substring)."},
                "limit": {"type": "integer", "description": f"Max files to return (default {_MAX_SEARCH_HITS})."},
            },
            "required": ["vault", "query"],
        },
    },
}

_OBSIDIAN_READ_SCHEMA = {
    "type": "function",
    "function": {
        "name": "kdna_notes_obsidian_read",
        "description": (
            "Read one note from an Obsidian vault (Markdown content, capped with a "
            "truncation flag). Read-only. Accepts a vault-relative path or note name."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "vault": {"type": "string", "description": "Vault folder path."},
                "path": {"type": "string", "description": "Vault-relative note path (extension optional)."},
            },
            "required": ["vault", "path"],
        },
    },
}

_FEISHU_STATUS_SCHEMA = {
    "type": "function",
    "function": {
        "name": "kdna_notes_feishu_status",
        "description": (
            "Check whether the official Feishu/Lark CLI (lark-cli) is installed and whether "
            "the user is authenticated. Read-only. Always call this before fetching Feishu "
            "docs so auth problems surface as actionable errors."
        ),
        "parameters": {"type": "object", "properties": {}},
    },
}

_FEISHU_FETCH_SCHEMA = {
    "type": "function",
    "function": {
        "name": "kdna_notes_feishu_fetch",
        "description": (
            "Fetch a Feishu/Lark document or wiki page as Markdown through the official "
            "lark-cli, using the user's own authenticated session. Read-only. Use it to pull "
            "a doc the user pointed at into judgment-source material."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "doc": {"type": "string", "description": "Document URL or token (docx/wiki)."},
                "doc_format": {
                    "type": "string",
                    "description": "Output format: markdown (default) or xml.",
                },
            },
            "required": ["doc"],
        },
    },
}

_FEISHU_SEARCH_SCHEMA = {
    "type": "function",
    "function": {
        "name": "kdna_notes_feishu_search",
        "description": (
            "Search the user's Feishu/Lark docs, wiki and sheets by keyword through the "
            "official lark-cli (drive +search), using the user's own authenticated session. "
            "Read-only. Use it to discover judgment-source material; fetch promising hits "
            "with kdna_notes_feishu_fetch."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Search keyword (max 30 chars; truncated beyond)."},
                "limit": {"type": "integer", "description": "Max results, 1-20 (default 15)."},
            },
            "required": ["query"],
        },
    },
}


def kdna_notes_tools() -> list:
    """Build the note-source agent tools. All read-only, approval-free."""

    def kdna_notes_obsidian_vaults() -> dict[str, Any]:
        vaults = discover_obsidian_vaults()
        return {"ok": True, "vaults": vaults, "count": len(vaults)}

    def kdna_notes_obsidian_list(
        vault: str, folder: Optional[str] = None, limit: int = _MAX_NOTES_LISTED
    ) -> dict[str, Any]:
        vault_dir, err = _resolve_vault(vault)
        if err is not None:
            return err
        assert vault_dir is not None
        if folder:
            _, dir_err = _resolve_note_dir(vault_dir, folder)
            if dir_err is not None:
                return dir_err
        notes = list_markdown_notes(vault_dir, folder=folder, limit=limit)
        return {"ok": True, "vault": str(vault_dir), "notes": notes, "count": len(notes)}

    def kdna_notes_obsidian_search(
        vault: str, query: str, limit: int = _MAX_SEARCH_HITS
    ) -> dict[str, Any]:
        vault_dir, err = _resolve_vault(vault)
        if err is not None:
            return err
        assert vault_dir is not None
        hits = search_notes(vault_dir, query, limit=limit)
        return {"ok": True, "vault": str(vault_dir), "hits": hits, "count": len(hits)}

    def kdna_notes_obsidian_read(vault: str, path: str) -> dict[str, Any]:
        vault_dir, err = _resolve_vault(vault)
        if err is not None:
            return err
        assert vault_dir is not None
        return read_note(vault_dir, path)

    def kdna_notes_feishu_status() -> dict[str, Any]:
        return feishu_status()

    def kdna_notes_feishu_fetch(doc: str, doc_format: str = "markdown") -> dict[str, Any]:
        return feishu_fetch_doc(doc, doc_format=doc_format)

    def kdna_notes_feishu_search(query: str, limit: int = 15) -> dict[str, Any]:
        return feishu_search_docs(query, limit=limit)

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

    read_caps = ["kdna", "judgment-assets", "notes"]

    return [
        _annotate(kdna_notes_obsidian_vaults, _OBSIDIAN_VAULTS_SCHEMA, "kdna", "low", False, read_caps),
        _annotate(kdna_notes_obsidian_list, _OBSIDIAN_LIST_SCHEMA, "kdna", "low", False, read_caps),
        _annotate(kdna_notes_obsidian_search, _OBSIDIAN_SEARCH_SCHEMA, "kdna", "low", False, read_caps),
        _annotate(kdna_notes_obsidian_read, _OBSIDIAN_READ_SCHEMA, "kdna", "low", False, read_caps),
        _annotate(kdna_notes_feishu_status, _FEISHU_STATUS_SCHEMA, "kdna", "low", False, read_caps),
        _annotate(kdna_notes_feishu_fetch, _FEISHU_FETCH_SCHEMA, "kdna", "low", False, read_caps),
        _annotate(kdna_notes_feishu_search, _FEISHU_SEARCH_SCHEMA, "kdna", "low", False, read_caps),
    ]
