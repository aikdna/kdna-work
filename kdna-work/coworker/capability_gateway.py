"""Unified on-demand capability & judgment discovery gateway (Wave E · Pillar E2).

OpenWork-style two-tool progressive discovery aggregating 5 domains behind one
consistent search/describe contract:

1. ``tool``           — native tools in :class:`coworker.tools.ToolRegistry`
2. ``mcp``            — live ``mcp__*`` tools and configured MCP servers
3. ``skill``          — installed skills via :class:`coworker.skills.SkillStore` / ``SkillLoader``
4. ``connector``      — connector descriptors via :func:`coworker.connectors.descriptors.list_descriptors`
5. ``kdna_judgment``  — KDNA library catalog/manifest metadata via :class:`coworker.tools.kdna_library.KdnaLibrary`

Security invariants (fail-closed):
* Protected ``.kdna`` assets (``protected=True``) return ONLY catalog/manifest
  and locked metadata — NEVER plaintext body, axioms, judgments, or local file paths.
* ``search_capabilities`` and ``describe_capability`` are NOT placed in
  ``engine._NON_PRIVATE_TOOLS`` so Lethal Trifecta stays fail-closed.
* Model-side tools live outside ``ToolRegistry`` (via ``engine._extra_tool_spec``)
  and are gated behind ``config.capability_gateway: bool = False`` (or
  ``tool_loading == "gateway"``), preserving the 97-tool registry invariant.
* Describing a ``tool`` or ``mcp`` tool in a session records its name in
  ``loaded_tools`` (``engine._turn_tool_loads``), reusing the monotonic
  session-scoped prompt-cache prefix.
"""

from __future__ import annotations

from pathlib import Path
import re
from typing import Any, Callable, Iterable, Optional

from .tools.tool_directory import namespace_of

CAPABILITY_KINDS: tuple[str, ...] = (
    "tool",
    "mcp",
    "skill",
    "connector",
    "kdna_judgment",
)
GATEWAY_TOOL_NAMES: tuple[str, ...] = (
    "search_capabilities",
    "describe_capability",
)
DEFAULT_SEARCH_LIMIT = 12
MAX_SEARCH_LIMIT = 50


def _first_line(text: Any, *, max_chars: int = 200) -> str:
    raw = str(text or "").strip()
    if not raw:
        return ""
    line = next((ln.strip() for ln in raw.splitlines() if ln.strip()), "")
    if len(line) <= max_chars:
        return line
    return line[: max_chars - 1].rstrip() + "…"


def _is_mcp_spec(spec: Any) -> bool:
    name = str(getattr(spec, "name", "") or "")
    if name.startswith(("mcp__", "mcp_h_")):
        return True
    meta = getattr(spec, "metadata", None)
    if str(getattr(meta, "category", "") or "").lower() == "mcp":
        return True
    extra = getattr(meta, "metadata", None)
    if isinstance(extra, dict) and isinstance(extra.get("mcp_source"), dict):
        return True
    return False


def _mcp_source_of(spec: Any) -> tuple[str, str]:
    meta = getattr(spec, "metadata", None)
    extra = getattr(meta, "metadata", None)
    if isinstance(extra, dict) and isinstance(extra.get("mcp_source"), dict):
        src = extra["mcp_source"]
        server = str(src.get("server") or "").strip()
        remote = str(src.get("tool") or "").strip()
        if server or remote:
            return server or "mcp", remote or str(getattr(spec, "name", ""))
    name = str(getattr(spec, "name", "") or "")
    if name.startswith("mcp__"):
        parts = name.split("__", 2)
        if len(parts) == 3:
            return parts[1], parts[2]
    return "mcp", name


def _normalize_kinds(
    kinds: Optional[Iterable[str] | str],
) -> tuple[Optional[list[str]], Optional[list[str]]]:
    """Parse and validate ``kinds`` -> ``(valid_list, invalid_list)``."""
    if kinds is None:
        return list(CAPABILITY_KINDS), None
    if isinstance(kinds, str):
        raw_items = [part.strip().lower() for part in kinds.split(",") if part.strip()]
    else:
        raw_items = [str(part or "").strip().lower() for part in kinds if str(part or "").strip()]
    if not raw_items:
        return list(CAPABILITY_KINDS), None
    invalid = [k for k in raw_items if k not in CAPABILITY_KINDS]
    if invalid:
        return None, invalid
    # Preserve canonical order without duplicates.
    seen: set[str] = set()
    ordered: list[str] = []
    for k in raw_items:
        if k not in seen:
            seen.add(k)
            ordered.append(k)
    return ordered, None


def _clamp_limit(limit: Any) -> int:
    if isinstance(limit, bool):
        return DEFAULT_SEARCH_LIMIT
    try:
        val = int(limit)
    except (TypeError, ValueError):
        return DEFAULT_SEARCH_LIMIT
    return max(1, min(MAX_SEARCH_LIMIT, val))


def _score_match(
    query: str,
    *,
    cap_id: str,
    title: str,
    summary: str,
    keywords: Iterable[str] = (),
) -> int:
    needle = str(query or "").strip().lower()
    if not needle:
        return 1

    id_l = cap_id.lower()
    title_l = title.lower()
    summary_l = summary.lower()
    kw_text = " ".join(str(k or "").lower() for k in keywords if k)
    haystack = f"{id_l} {title_l} {summary_l} {kw_text}".strip()

    if needle == id_l or needle == title_l:
        return 100
    if title_l.startswith(needle) or id_l.endswith(f":{needle}"):
        return 85
    if needle in title_l:
        return 65
    if needle in haystack:
        return 45

    # Multi-term matching (supports both whitespace-separated words and CJK tokens).
    raw_terms = [t for t in re.split(r"[\s,/]+", needle) if t]
    word_terms = [t for t in re.findall(r"[^\W_]+", needle) if t]
    terms = list(dict.fromkeys([*raw_terms, *word_terms]))
    if not terms:
        return 0

    matched = 0
    title_hits = 0
    for term in terms:
        if term in title_l or term in id_l:
            matched += 1
            title_hits += 1
        elif term in haystack:
            matched += 1
    if matched == 0:
        return 0
    # Prefer candidates matching all terms.
    bonus = 20 if matched == len(terms) else 0
    return bonus + title_hits * 6 + matched * 3


def _resolve_maybe_callable(obj: Any) -> Any:
    if callable(obj):
        try:
            return obj()
        except Exception:  # noqa: BLE001 — degraded source must not break other domains
            return None
    return obj


def _is_kdna_entry_protected(entry: Any) -> bool:
    """Fail-closed protection check covering all KdnaLibrary protection indicators."""
    if not isinstance(entry, dict):
        return True
    if bool(entry.get("protected", False)):
        return True
    if bool(entry.get("requires_decryption", False)):
        return True
    if str(entry.get("read_channel") or "").strip().lower() == "protected":
        return True
    if bool(entry.get("protection")):
        return True
    if bool(entry.get("protection_recovery_required", False)):
        return True
    return False


class CapabilityGateway:
    """Unified search + progressive description gateway across 5 capability domains."""

    def __init__(
        self,
        *,
        registry: Any = None,
        loaded_tools: Optional[set[str]] = None,
        skill_store: Any = None,
        skill_loader: Any = None,
        allowed_skills: Any = None,
        workspace: Optional[str | Path] = None,
        mcp_provider: Optional[Callable[[], list[dict[str, Any]]]] = None,
        connector_provider: Optional[Callable[[], list[dict[str, Any]]]] = None,
        kdna_library: Any = None,
        include_disabled_skills: bool = False,
    ) -> None:
        self._registry = registry
        self.loaded_tools = loaded_tools
        self._skill_store = skill_store
        self._skill_loader = skill_loader
        self._allowed_skills = allowed_skills
        self._workspace = Path(workspace).expanduser() if workspace else None
        self._mcp_provider = mcp_provider
        self._connector_provider = connector_provider
        self._kdna_library = kdna_library
        self._include_disabled_skills = bool(include_disabled_skills)

    # -- domain collectors ----------------------------------------------------
    def _registry_specs(self) -> list[Any]:
        reg = _resolve_maybe_callable(self._registry)
        if reg is None:
            return []
        tools_map = getattr(reg, "_tools", None)
        if isinstance(tools_map, dict):
            return list(tools_map.values())
        return []

    def _allowed_skill_set(self) -> Optional[set[str]]:
        if self._allowed_skills is None:
            return None
        val = self._allowed_skills() if callable(self._allowed_skills) else self._allowed_skills
        if val is None:
            return None
        return {str(n) for n in val}

    def _collect_tools(self) -> list[tuple[dict[str, Any], list[str]]]:
        items: list[tuple[dict[str, Any], list[str]]] = []
        for spec in sorted(self._registry_specs(), key=lambda s: str(getattr(s, "name", ""))):
            if _is_mcp_spec(spec):
                continue
            fn = (spec.schema or {}).get("function", {}) if isinstance(spec.schema, dict) else {}
            desc = str(fn.get("description") or "")
            ns = namespace_of(spec)
            card = {
                "id": f"tool:{spec.name}",
                "kind": "tool",
                "title": spec.name,
                "summary": _first_line(desc),
                "source": ns,
            }
            items.append((card, [spec.name, ns, desc]))
        return items

    def _collect_mcp(self) -> list[tuple[dict[str, Any], list[str]]]:
        items: list[tuple[dict[str, Any], list[str]]] = []
        seen_servers: set[str] = set()
        for spec in sorted(self._registry_specs(), key=lambda s: str(getattr(s, "name", ""))):
            if not _is_mcp_spec(spec):
                continue
            fn = (spec.schema or {}).get("function", {}) if isinstance(spec.schema, dict) else {}
            desc = str(fn.get("description") or "")
            server, remote = _mcp_source_of(spec)
            seen_servers.add(server)
            card = {
                "id": f"mcp:{spec.name}",
                "kind": "mcp",
                "title": spec.name,
                "summary": _first_line(desc or f"MCP tool {remote} ({server})"),
                "source": f"mcp:{server}",
            }
            items.append((card, [spec.name, server, remote, desc]))

        if callable(self._mcp_provider):
            try:
                rows = self._mcp_provider() or []
            except Exception:  # noqa: BLE001
                rows = []
            for row in rows:
                if not isinstance(row, dict):
                    continue
                server_name = str(row.get("name") or "").strip()
                if not server_name:
                    continue
                status = str(row.get("status") or "configured")
                transport = str(row.get("transport") or "stdio")
                count = row.get("tools")
                summary = f"MCP server ({transport}, {status})"
                if isinstance(count, int):
                    summary = f"MCP server ({transport}, {status}, {count} tools)"
                card = {
                    "id": f"mcp:server:{server_name}",
                    "kind": "mcp",
                    "title": server_name,
                    "summary": summary,
                    "source": "mcp:config",
                }
                items.append((card, [server_name, transport, status, "mcp"]))
        return items

    def _skill_rows(self) -> list[dict[str, Any]]:
        allowed = self._allowed_skill_set()
        rows: list[dict[str, Any]] = []
        store = _resolve_maybe_callable(self._skill_store)
        if store is not None and hasattr(store, "rows"):
            try:
                raw_rows = store.rows(self._workspace)
            except Exception:  # noqa: BLE001
                raw_rows = []
            for row in raw_rows:
                if not isinstance(row, dict):
                    continue
                name = str(row.get("name") or "").strip()
                if not name:
                    continue
                if allowed is not None and name not in allowed:
                    continue
                if not self._include_disabled_skills and row.get("enabled") is False:
                    continue
                rows.append(dict(row))
            return rows

        loader = _resolve_maybe_callable(self._skill_loader)
        if loader is not None and hasattr(loader, "names"):
            try:
                if hasattr(loader, "rescan"):
                    loader.rescan()
                names = list(loader.names())
            except Exception:  # noqa: BLE001
                names = []
            for name in sorted(names):
                if allowed is not None and name not in allowed:
                    continue
                try:
                    skill = loader.get(name) if hasattr(loader, "get") else None
                except Exception:  # noqa: BLE001
                    skill = None
                if skill is None:
                    continue
                rows.append(
                    {
                        "name": str(getattr(skill, "name", name) or name),
                        "description": str(getattr(skill, "description", "") or ""),
                        "instructions": str(getattr(skill, "instructions", "") or ""),
                        "scope": str(getattr(skill, "scope", "local") or "local"),
                        "source": str(getattr(skill, "source", "local") or "local"),
                        "enabled": True,
                        "files": 0,
                    }
                )
        return rows

    def _collect_skills(self) -> list[tuple[dict[str, Any], list[str]]]:
        items: list[tuple[dict[str, Any], list[str]]] = []
        for row in sorted(self._skill_rows(), key=lambda r: str(r.get("name") or "")):
            name = str(row.get("name") or "")
            desc = str(row.get("description") or "")
            scope = str(row.get("scope") or "local")
            source = str(row.get("source") or scope)
            card = {
                "id": f"skill:{name}",
                "kind": "skill",
                "title": name,
                "summary": _first_line(desc),
                "source": f"skill:{source}",
            }
            items.append((card, [name, desc, scope, source]))
        return items

    def _connector_live_map(self) -> dict[str, dict[str, Any]]:
        if not callable(self._connector_provider):
            return {}
        try:
            rows = self._connector_provider() or []
        except Exception:  # noqa: BLE001
            return {}
        out: dict[str, dict[str, Any]] = {}
        for row in rows:
            if isinstance(row, dict) and row.get("name"):
                out[str(row["name"])] = row
        return out

    def _collect_connectors(self) -> list[tuple[dict[str, Any], list[str]]]:
        from .connectors.descriptors import list_descriptors

        live = self._connector_live_map()
        items: list[tuple[dict[str, Any], list[str]]] = []
        for desc in sorted(list_descriptors(), key=lambda d: d.name):
            src = "connector:experimental" if getattr(desc, "experimental", False) else "connector:builtin"
            card: dict[str, Any] = {
                "id": f"connector:{desc.name}",
                "kind": "connector",
                "title": desc.title or desc.name,
                "summary": _first_line(desc.blurb),
                "source": src,
            }
            if desc.name in live:
                card["connected"] = bool(live[desc.name].get("connected", False))
            aliases = list(getattr(desc, "aliases", ()) or ())
            items.append((card, [desc.name, desc.title, desc.blurb, desc.auth, *aliases]))
        return items

    def _kdna_entries(self) -> list[dict[str, Any]]:
        lib = _resolve_maybe_callable(self._kdna_library)
        if lib is None or not hasattr(lib, "assets"):
            return []
        try:
            raw = lib.assets(include_disabled=False, include_hidden=False)
        except TypeError:
            try:
                raw = lib.assets()
            except Exception:  # noqa: BLE001
                return []
        except Exception:  # noqa: BLE001
            return []
        return [dict(e) for e in (raw or []) if isinstance(e, dict)]

    def _collect_kdna_judgments(self) -> list[tuple[dict[str, Any], list[str]]]:
        items: list[tuple[dict[str, Any], list[str]]] = []
        # Deduplicate multiple versions per asset_id in search results, preferring latest entry.
        by_asset: dict[str, dict[str, Any]] = {}
        for entry in self._kdna_entries():
            aid = str(entry.get("asset_id") or "").strip()
            if not aid:
                continue
            by_asset[aid] = entry

        for aid in sorted(by_asset):
            entry = by_asset[aid]
            title = str(entry.get("title") or aid)
            version = str(entry.get("version") or "")
            domain = str(entry.get("domain") or "")
            tags = [str(t).strip() for t in (entry.get("tags") or []) if isinstance(t, str) and t.strip()]
            entry_keywords = [
                str(k).strip()
                for k in (entry.get("keywords") or [])
                if isinstance(k, str) and k.strip()
            ]
            combined_terms = list(dict.fromkeys([*tags, *entry_keywords]))
            summary_raw = (
                entry.get("summary")
                or entry.get("description")
                or (f"{domain} · {', '.join(combined_terms)}" if (domain or combined_terms) else "")
            )
            protected = _is_kdna_entry_protected(entry)
            card: dict[str, Any] = {
                "id": f"kdna_judgment:{aid}",
                "kind": "kdna_judgment",
                "title": title,
                "summary": _first_line(summary_raw),
                "source": "kdna_library",
                "asset_id": aid,
                "version": version,
                "protected": protected,
            }
            items.append((card, [aid, title, domain, *combined_terms, str(summary_raw or "")]))
        return items

    # -- public gateway API ---------------------------------------------------
    def search_capabilities(
        self,
        query: str = "",
        kinds: Optional[Iterable[str] | str] = None,
        limit: int = DEFAULT_SEARCH_LIMIT,
    ) -> dict[str, Any]:
        """Search across aggregated capability domains; returns lightweight summary cards only."""
        selected_kinds, invalid = _normalize_kinds(kinds)
        if invalid:
            return {
                "ok": False,
                "code": "invalid_capability_kind",
                "error": f"Unknown capability kind(s): {', '.join(invalid)}",
                "allowed_kinds": list(CAPABILITY_KINDS),
            }
        assert selected_kinds is not None
        cap_limit = _clamp_limit(limit)

        collectors: dict[str, Callable[[], list[tuple[dict[str, Any], list[str]]]]] = {
            "tool": self._collect_tools,
            "mcp": self._collect_mcp,
            "skill": self._collect_skills,
            "connector": self._collect_connectors,
            "kdna_judgment": self._collect_kdna_judgments,
        }

        scored: list[tuple[int, int, str, dict[str, Any]]] = []
        kind_order = {k: idx for idx, k in enumerate(selected_kinds)}
        for kind in selected_kinds:
            for card, keywords in collectors[kind]():
                score = _score_match(
                    query,
                    cap_id=str(card.get("id") or ""),
                    title=str(card.get("title") or ""),
                    summary=str(card.get("summary") or ""),
                    keywords=keywords,
                )
                if score > 0:
                    scored.append((score, kind_order[kind], str(card.get("id") or ""), card))

        scored.sort(key=lambda item: (-item[0], item[1], item[2]))
        total_matched = len(scored)
        items = [card for _, _, _, card in scored[:cap_limit]]
        return {
            "ok": True,
            "query": str(query or ""),
            "kinds": selected_kinds,
            "count": len(items),
            "total": total_matched,
            "total_matched": total_matched,
            "items": items,
        }

    def describe_capability(self, capability_id: str) -> dict[str, Any]:
        """Fetch on-demand full details for one capability.

        * ``tool`` / ``mcp``: full JSON Schema; also loads the tool name into
          ``self.loaded_tools`` (session monotonic prefix cache) when bound.
        * ``skill``: full skill instructions & metadata.
        * ``connector``: descriptor fields schema & setup instructions (zero secrets).
        * ``kdna_judgment``: manifest + catalog coordinates; **for ``protected=True``
          assets, returns manifest & locked metadata ONLY — never plaintext.**
        """
        raw_id = str(capability_id or "").strip()
        if not raw_id:
            return {
                "ok": False,
                "code": "invalid_capability_id",
                "error": "capability_id is required",
            }

        if ":" in raw_id:
            prefix, target = raw_id.split(":", 1)
            prefix = prefix.strip().lower()
            target = target.strip()
        else:
            prefix, target = "", raw_id

        if prefix == "tool":
            return self._describe_tool(target, expected_mcp=False)
        if prefix == "mcp":
            if target.startswith("server:"):
                return self._describe_mcp_server(target[len("server:") :].strip())
            return self._describe_tool(target, expected_mcp=True)
        if prefix == "skill":
            return self._describe_skill(target)
        if prefix == "connector":
            return self._describe_connector(target)
        if prefix == "kdna_judgment":
            return self._describe_kdna_judgment(target)

        # Bare name convenience fallback: try tool/mcp in registry first.
        reg = _resolve_maybe_callable(self._registry)
        if reg is not None and hasattr(reg, "get"):
            spec = reg.get(raw_id)
            if spec is not None:
                return self._describe_tool(raw_id, expected_mcp=_is_mcp_spec(spec))

        return {
            "ok": False,
            "code": "capability_not_found",
            "error": f"Unknown capability: {raw_id}",
            "capability_id": raw_id,
        }

    # -- per-domain describers ------------------------------------------------
    def _describe_tool(self, name: str, *, expected_mcp: bool) -> dict[str, Any]:
        reg = _resolve_maybe_callable(self._registry)
        spec = reg.get(name) if (reg is not None and hasattr(reg, "get")) else None
        if spec is None or _is_mcp_spec(spec) != expected_mcp:
            kind = "mcp" if expected_mcp else "tool"
            return {
                "ok": False,
                "code": "capability_not_found",
                "error": f"Unknown {kind} capability: {name}",
                "capability_id": f"{kind}:{name}",
            }

        loaded_into_session = False
        if self.loaded_tools is not None:
            self.loaded_tools.add(spec.name)
            loaded_into_session = True

        fn = (spec.schema or {}).get("function", {}) if isinstance(spec.schema, dict) else {}
        desc = str(fn.get("description") or "")
        meta = getattr(spec, "metadata", None)
        kind = "mcp" if expected_mcp else "tool"
        out: dict[str, Any] = {
            "ok": True,
            "id": f"{kind}:{spec.name}",
            "kind": kind,
            "name": spec.name,
            "title": spec.name,
            "summary": _first_line(desc),
            "description": desc,
            "schema": spec.schema,
            "risk_level": getattr(meta, "risk_level", None),
            "requires_approval": getattr(meta, "requires_approval", None),
            "loaded_into_session": loaded_into_session,
        }
        if expected_mcp:
            server, remote = _mcp_source_of(spec)
            out["source"] = f"mcp:{server}"
            out["server"] = server
            out["remote_tool"] = remote
        else:
            ns = namespace_of(spec)
            out["source"] = ns
            out["namespace"] = ns
        return out

    def _describe_mcp_server(self, server_name: str) -> dict[str, Any]:
        if callable(self._mcp_provider):
            try:
                rows = self._mcp_provider() or []
            except Exception:  # noqa: BLE001
                rows = []
            for row in rows:
                if isinstance(row, dict) and str(row.get("name") or "").strip() == server_name:
                    return {
                        "ok": True,
                        "id": f"mcp:server:{server_name}",
                        "kind": "mcp",
                        "title": server_name,
                        "server": server_name,
                        "source": "mcp:config",
                        "transport": str(row.get("transport") or "stdio"),
                        "status": str(row.get("status") or "configured"),
                        "enabled": bool(row.get("enabled", True)),
                        "trust": str(row.get("trust") or "gated"),
                        "tool_count": row.get("tools"),
                    }
        return {
            "ok": False,
            "code": "capability_not_found",
            "error": f"Unknown MCP server: {server_name}",
            "capability_id": f"mcp:server:{server_name}",
        }

    def _describe_skill(self, name: str) -> dict[str, Any]:
        for row in self._skill_rows():
            if str(row.get("name") or "") == name:
                return {
                    "ok": True,
                    "id": f"skill:{name}",
                    "kind": "skill",
                    "name": name,
                    "title": name,
                    "summary": _first_line(row.get("description") or ""),
                    "description": str(row.get("description") or ""),
                    "instructions": str(row.get("instructions") or ""),
                    "scope": str(row.get("scope") or "local"),
                    "source": f"skill:{row.get('source') or row.get('scope') or 'local'}",
                    "enabled": bool(row.get("enabled", True)),
                    "files": int(row.get("files") or 0),
                }
        return {
            "ok": False,
            "code": "capability_not_found",
            "error": f"Unknown skill: {name}",
            "capability_id": f"skill:{name}",
        }

    def _describe_connector(self, name: str) -> dict[str, Any]:
        from .connectors.descriptors import get_descriptor

        desc = get_descriptor(name)
        if desc is None:
            return {
                "ok": False,
                "code": "capability_not_found",
                "error": f"Unknown connector: {name}",
                "capability_id": f"connector:{name}",
            }
        live = self._connector_live_map().get(desc.name) or {}
        src = "connector:experimental" if getattr(desc, "experimental", False) else "connector:builtin"
        return {
            "ok": True,
            "id": f"connector:{desc.name}",
            "kind": "connector",
            "name": desc.name,
            "title": desc.title or desc.name,
            "summary": _first_line(desc.blurb),
            "blurb": desc.blurb,
            "source": src,
            "auth": desc.auth,
            "two_way": bool(desc.two_way),
            "channels": bool(desc.channels),
            "available": bool(desc.available),
            "connected": bool(live.get("connected", False)) if live else None,
            "aliases": list(getattr(desc, "aliases", ()) or ()),
            "one_way_note": str(getattr(desc, "one_way_note", "") or ""),
            "setup_url": str(getattr(desc, "setup_url", "") or ""),
            "docs": str(getattr(desc, "docs", "") or ""),
            "mcp_backed": bool(getattr(desc, "mcp_url", "")),
            "fields": [f.to_dict() for f in (desc.fields or [])],
            "instructions": list(desc.instructions or []),
        }

    def _describe_kdna_judgment(self, target: str) -> dict[str, Any]:
        requested_version: Optional[str] = None
        asset_id = target
        if "@" in target:
            asset_id, requested_version = target.rsplit("@", 1)
            asset_id = asset_id.strip()
            requested_version = requested_version.strip() or None

        entries = [
            e
            for e in self._kdna_entries()
            if str(e.get("asset_id") or "").strip() == asset_id
            and (requested_version is None or str(e.get("version") or "").strip() == requested_version)
        ]
        if not entries:
            return {
                "ok": False,
                "code": "capability_not_found",
                "error": f"Unknown KDNA judgment asset: {target}",
                "capability_id": f"kdna_judgment:{target}",
            }

        entry = entries[-1]
        version = str(entry.get("version") or "")
        title = str(entry.get("title") or asset_id)
        domain = str(entry.get("domain") or "")
        tags = [str(t).strip() for t in (entry.get("tags") or []) if isinstance(t, str) and t.strip()]
        entry_keywords = [
            str(k).strip()
            for k in (entry.get("keywords") or [])
            if isinstance(k, str) and k.strip()
        ]
        combined_terms = list(dict.fromkeys([*tags, *entry_keywords]))
        summary_raw = (
            entry.get("summary")
            or entry.get("description")
            or (f"{domain} · {', '.join(combined_terms)}" if (domain or combined_terms) else "")
        )
        protected = _is_kdna_entry_protected(entry)

        # SECURITY IRON LAW: protected/encrypted .kdna assets NEVER read file bytes or expose plaintext.
        if protected:
            return {
                "ok": True,
                "id": f"kdna_judgment:{asset_id}",
                "kind": "kdna_judgment",
                "asset_id": asset_id,
                "version": version,
                "title": title,
                "summary": _first_line(summary_raw),
                "source": "kdna_library",
                "domain": domain,
                "tags": combined_terms,
                "keywords": entry_keywords,
                "state": str(entry.get("state") or ""),
                "lifecycle": str(entry.get("lifecycle") or "user"),
                "protected": True,
                "requires_decryption": bool(
                    entry.get("requires_decryption", False)
                    or str(entry.get("read_channel") or "").strip().lower() == "protected"
                    or bool(entry.get("protection"))
                    or bool(entry.get("protection_recovery_required", False))
                ),
                "locked": True,
                "code": "KDNA_PROTECTION_REQUIRES_KEY",
                "catalog": [],
                "note": (
                    "This judgment asset is protected. Returning manifest and locked "
                    "metadata only; plaintext content requires authorized protected access."
                ),
            }

        # Unprotected asset: return catalog coordinates only (never full body dump).
        catalog_coords: list[dict[str, Any]] = []
        lib = _resolve_maybe_callable(self._kdna_library)
        if lib is not None and hasattr(lib, "native_read"):
            try:
                read_res = lib.native_read(asset_id, version=version or None, mode="catalog")
            except Exception:  # noqa: BLE001
                read_res = None
            if isinstance(read_res, dict) and read_res.get("ok"):
                raw_cat = read_res.get("catalog")
                items_list = (
                    raw_cat
                    if isinstance(raw_cat, list)
                    else (raw_cat.get("items") or raw_cat.get("judgments") or [])
                    if isinstance(raw_cat, dict)
                    else []
                )
                for item in items_list:
                    if not isinstance(item, dict):
                        continue
                    coord: dict[str, Any] = {
                        "id": str(item.get("id") or item.get("judgment_id") or ""),
                        "title": str(item.get("title") or item.get("name") or ""),
                        "kind": str(item.get("kind") or item.get("section") or ""),
                    }
                    if item.get("summary"):
                        coord["summary"] = _first_line(item.get("summary"))
                    if coord["id"] or coord["title"]:
                        catalog_coords.append(coord)

        return {
            "ok": True,
            "id": f"kdna_judgment:{asset_id}",
            "kind": "kdna_judgment",
            "asset_id": asset_id,
            "version": version,
            "sha256": str(entry.get("sha256") or entry.get("asset_sha256") or ""),
            "title": title,
            "summary": _first_line(summary_raw),
            "source": "kdna_library",
            "domain": domain,
            "tags": combined_terms,
            "keywords": entry_keywords,
            "state": str(entry.get("state") or ""),
            "lifecycle": str(entry.get("lifecycle") or "user"),
            "protected": False,
            "requires_decryption": False,
            "locked": False,
            "catalog": catalog_coords,
        }


# --------------------------------------------------------------------------- #
# Model-side 2-tool adapters (outside ToolRegistry, wired via _extra_tool_spec)
# --------------------------------------------------------------------------- #


def gateway_tools(gateway: CapabilityGateway) -> list[Callable[..., Any]]:
    """Build the two model-side gateway tools bound to ``gateway``."""
    from coworker.tools import schema as ai

    def search_capabilities(query: str = "", kinds: str = "", limit: int = DEFAULT_SEARCH_LIMIT) -> dict:
        """Search tools, MCP servers, skills, connectors, and KDNA judgment catalog metadata.

        Returns lightweight summary cards (id, kind, title, summary, source). Call
        ``describe_capability(capability_id)`` to load full schemas, skill instructions,
        connector parameters, or KDNA catalog coordinates on demand.

        Args:
            query (str): Keywords to match (empty lists available capabilities).
            kinds (str): Optional comma-separated filter from tool,mcp,skill,connector,kdna_judgment.
            limit (int): Maximum number of summary cards to return (1-50, default 12).
        """
        return gateway.search_capabilities(query=query, kinds=kinds or None, limit=limit)

    def describe_capability(capability_id: str) -> dict:
        """Load full details for one capability id returned by ``search_capabilities``.

        When describing a ``tool:<name>`` or ``mcp:<name>``, its full JSON schema is
        loaded into this session's tool table for subsequent model calls. Protected
        ``.kdna`` assets return manifest and locked metadata only (never plaintext).

        Args:
            capability_id (str): Capability id such as ``tool:save_skill``, ``skill:foo``, ``connector:slack``, or ``kdna_judgment:kdna:x``.
        """
        return gateway.describe_capability(capability_id)

    meta = ai.ToolMetadata(
        category="search",
        risk_level="low",
        capabilities=["search"],
        requires_approval=False,
    )
    return [
        ai.tool(search_capabilities, metadata=meta),
        ai.tool(describe_capability, metadata=meta),
    ]


def gateway_tool_specs(gateway: CapabilityGateway) -> list[Any]:
    """Return executable ``ToolSpec`` objects for both gateway tools (outside ToolRegistry)."""
    from .tools.registry import ToolSpec, _schema_for

    specs: list[Any] = []
    for wrapped in gateway_tools(gateway):
        specs.append(
            ToolSpec(
                name=wrapped.__name__,
                schema=_schema_for(wrapped),
                func=wrapped,
                metadata=getattr(wrapped, "__aisuite_tool_metadata__", None),
            )
        )
    return specs


def gateway_tool_spec(name: str, gateway: CapabilityGateway) -> Optional[Any]:
    """Resolve one gateway tool ``ToolSpec`` by name, or None."""
    if name not in GATEWAY_TOOL_NAMES:
        return None
    for spec in gateway_tool_specs(gateway):
        if spec.name == name:
            return spec
    return None


__all__ = [
    "CAPABILITY_KINDS",
    "CapabilityGateway",
    "DEFAULT_SEARCH_LIMIT",
    "GATEWAY_TOOL_NAMES",
    "MAX_SEARCH_LIMIT",
    "gateway_tool_spec",
    "gateway_tool_specs",
    "gateway_tools",
]
