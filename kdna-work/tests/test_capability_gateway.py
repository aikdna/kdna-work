"""Tests for Wave E Pillar E2: unified on-demand capability & judgment discovery gateway.

Covers:
1. 5-domain aggregation (tool, mcp, skill, connector, kdna_judgment) with progressive disclosure.
2. Protected `.kdna` security iron law: manifest & locked metadata ONLY, never plaintext or native_read.
3. Lethal Trifecta fail-closed: gateway tools are NEVER in `_NON_PRIVATE_TOOLS`.
4. 97-tool registry invariant and default-off gating (`capability_gateway=False`).
5. Session monotonic prefix-cache reuse via `engine._turn_tool_loads`.
6. Modular HTTP routes (`GET /v1/capabilities/search`, `GET /v1/capabilities/describe`) & access guards.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from coworker.tools import schema as ai
from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from coworker.capability_gateway import (
    CAPABILITY_KINDS,
    CapabilityGateway,
    GATEWAY_TOOL_NAMES,
)
from coworker.config import Config
from coworker.engine import TurnEngine, _NON_PRIVATE_TOOLS
from coworker.permissions import PermissionEngine
from coworker.providers import AssistantTurn, ModelCapabilities, ProviderClient, ToolCall
from coworker.providers.base import StreamChunk
from coworker.server.capability_routes import register_capability_routes
from coworker.server.manager import SessionManager
from coworker.skills import SkillStore
from coworker.super_assistant import AssistantIdentityError
from coworker.tools import ToolRegistry
from coworker.tools.tool_directory import RESIDENT_TOOLS


class _FakeKdnaLibrary:
    """In-memory KDNA library stub with both open and protected assets."""

    def __init__(self) -> None:
        self.native_read_calls: list[tuple[str, Any, str]] = []
        self._entries = [
            {
                "asset_id": "kdna:editorial:tone-guide",
                "version": "1.2.0",
                "title": "Editorial Tone Guide",
                "summary": "Judgment criteria for clear executive prose",
                "domain": "editorial",
                "tags": ["writing", "tone"],
                "state": "enabled",
                "lifecycle": "user",
                "sha256": "sha256:" + "a" * 64,
                "protected": False,
            },
            {
                "asset_id": "kdna:secret:pricing-playbook",
                "version": "2.0.0",
                "title": "Confidential Pricing Playbook",
                "summary": "Locked enterprise pricing judgment catalog",
                "domain": "commercial",
                "tags": ["pricing", "confidential"],
                "state": "enabled",
                "lifecycle": "user",
                "file": "/tmp/should-never-leak/secret.kdna",
                "protected": True,
                "plaintext_body": "SUPER_SECRET_DISCOUNT_FLOOR_42_PERCENT",
            },
        ]

    def assets(self, include_disabled: bool = True, include_hidden: bool = False) -> list[dict[str, Any]]:
        return [dict(e) for e in self._entries]

    def native_read(
        self,
        asset_id: str,
        version: Any = None,
        mode: str = "catalog",
        **kwargs: Any,
    ) -> dict[str, Any]:
        self.native_read_calls.append((asset_id, version, mode))
        if asset_id == "kdna:secret:pricing-playbook":
            raise AssertionError("native_read MUST NEVER be called for protected assets")
        return {
            "ok": True,
            "catalog": [
                {
                    "id": "j-lead-first",
                    "title": "Lead with the decision",
                    "kind": "axiom",
                    "summary": "Put the recommendation in sentence one.",
                }
            ],
        }


def _sample_registry() -> ToolRegistry:
    reg = ToolRegistry()

    def read_file(path: str) -> dict:
        """Read a UTF-8 text file from the workspace."""
        return {"ok": True, "path": path}

    def save_skill(name: str, instructions: str) -> dict:
        """Propose installing a finished reusable skill."""
        return {"ok": True, "name": name}

    def mcp_github_issues(repo: str) -> dict:
        return {"ok": True, "repo": repo}

    mcp_github_issues.__name__ = "mcp__github__list_issues"
    mcp_github_issues.__doc__ = "List open GitHub issues for a repository."
    mcp_github_issues.__aisuite_tool_metadata__ = ai.ToolMetadata(
        name="mcp__github__list_issues",
        category="mcp",
        risk_level="medium",
        capabilities=["github"],
        requires_approval=True,
        metadata={"mcp_source": {"server": "github", "tool": "list_issues"}},
    )
    mcp_github_issues.__coworker_schema__ = {
        "type": "function",
        "function": {
            "name": "mcp__github__list_issues",
            "description": "List open GitHub issues for a repository.",
            "parameters": {
                "type": "object",
                "properties": {"repo": {"type": "string"}},
                "required": ["repo"],
            },
        },
    }

    reg.register(read_file)
    reg.register(save_skill)
    reg.register(mcp_github_issues)
    return reg


def _make_skill_store(tmp_path: Path) -> SkillStore:
    store = SkillStore(global_dir=tmp_path / "skills")
    store.create(
        name="quarterly-brief",
        description="Draft executive quarterly brief from project notes",
        instructions="Step 1: gather KPIs.\nStep 2: highlight risks first.",
        scope="global",
    )
    return store


# --------------------------------------------------------------------------- #
# 1. 5-domain aggregation & progressive disclosure
# --------------------------------------------------------------------------- #


def test_gateway_aggregates_all_five_domains_and_returns_lightweight_cards(tmp_path: Path):
    reg = _sample_registry()
    loaded: set[str] = set()
    skills = _make_skill_store(tmp_path)
    lib = _FakeKdnaLibrary()

    gw = CapabilityGateway(
        registry=reg,
        loaded_tools=loaded,
        skill_store=skills,
        mcp_provider=lambda: [
            {"name": "linear", "transport": "http", "status": "configured", "enabled": True, "trust": "gated"}
        ],
        kdna_library=lib,
    )

    res = gw.search_capabilities(query="", limit=50)
    assert res["ok"] is True
    assert set(res["kinds"]) == set(CAPABILITY_KINDS)
    found_kinds = {item["kind"] for item in res["items"]}
    assert found_kinds == {"tool", "mcp", "skill", "connector", "kdna_judgment"}

    # Lightweight cards ONLY: no full schema / instructions / fields / plaintext body.
    for item in res["items"]:
        assert {"id", "kind", "title", "summary", "source"} <= set(item.keys())
        assert "schema" not in item
        assert "instructions" not in item
        assert "fields" not in item
        assert "plaintext_body" not in item

    # Searching does NOT mutate loaded_tools.
    assert loaded == set()


def test_gateway_kind_filtering_and_invalid_kind_rejection(tmp_path: Path):
    gw = CapabilityGateway(
        registry=_sample_registry(),
        skill_store=_make_skill_store(tmp_path),
        kdna_library=_FakeKdnaLibrary(),
    )

    only_skills = gw.search_capabilities(query="quarterly", kinds=["skill"])
    assert only_skills["ok"] is True
    assert [i["id"] for i in only_skills["items"]] == ["skill:quarterly-brief"]

    csv_kinds = gw.search_capabilities(query="slack", kinds="connector,tool")
    assert csv_kinds["ok"] is True
    assert any(i["id"] == "connector:slack" for i in csv_kinds["items"])

    bad = gw.search_capabilities(query="x", kinds=["bogus_domain"])
    assert bad["ok"] is False
    assert bad["code"] == "invalid_capability_kind"


def test_describe_capability_loads_tools_and_mcp_into_session_cache_and_describes_others(tmp_path: Path):
    reg = _sample_registry()
    loaded: set[str] = set()
    lib = _FakeKdnaLibrary()
    gw = CapabilityGateway(
        registry=reg,
        loaded_tools=loaded,
        skill_store=_make_skill_store(tmp_path),
        kdna_library=lib,
    )

    # Tool describe -> full schema + monotonic session load
    tool_detail = gw.describe_capability("tool:save_skill")
    assert tool_detail["ok"] is True
    assert tool_detail["name"] == "save_skill"
    assert tool_detail["schema"]["function"]["name"] == "save_skill"
    assert tool_detail["loaded_into_session"] is True
    assert "save_skill" in loaded

    # MCP describe -> full schema + monotonic session load
    mcp_detail = gw.describe_capability("mcp:mcp__github__list_issues")
    assert mcp_detail["ok"] is True
    assert mcp_detail["server"] == "github"
    assert mcp_detail["remote_tool"] == "list_issues"
    assert mcp_detail["schema"]["function"]["name"] == "mcp__github__list_issues"
    assert "mcp__github__list_issues" in loaded

    # Skill describe -> full instructions
    skill_detail = gw.describe_capability("skill:quarterly-brief")
    assert skill_detail["ok"] is True
    assert "Step 1: gather KPIs." in skill_detail["instructions"]

    # Connector describe -> fields schema & instructions, zero secrets
    conn_detail = gw.describe_capability("connector:slack")
    assert conn_detail["ok"] is True
    assert conn_detail["name"] == "slack"
    assert isinstance(conn_detail["fields"], list)

    # Unprotected KDNA describe -> catalog coordinates
    kdna_detail = gw.describe_capability("kdna_judgment:kdna:editorial:tone-guide")
    assert kdna_detail["ok"] is True
    assert kdna_detail["protected"] is False
    assert kdna_detail["locked"] is False
    assert kdna_detail["catalog"] == [
        {
            "id": "j-lead-first",
            "title": "Lead with the decision",
            "kind": "axiom",
            "summary": "Put the recommendation in sentence one.",
        }
    ]
    assert lib.native_read_calls == [("kdna:editorial:tone-guide", "1.2.0", "catalog")]


# --------------------------------------------------------------------------- #
# 2. Security Iron Law #1: Protected .kdna never leaks plaintext
# --------------------------------------------------------------------------- #


def test_protected_kdna_returns_only_manifest_and_locked_metadata_never_plaintext():
    lib = _FakeKdnaLibrary()
    gw = CapabilityGateway(kdna_library=lib)

    search_res = gw.search_capabilities(query="pricing", kinds=["kdna_judgment"])
    assert search_res["ok"] is True
    assert len(search_res["items"]) == 1
    card = search_res["items"][0]
    assert card["id"] == "kdna_judgment:kdna:secret:pricing-playbook"
    assert card["protected"] is True
    assert "SUPER_SECRET_DISCOUNT_FLOOR_42_PERCENT" not in str(search_res)
    assert "/tmp/should-never-leak" not in str(search_res)

    detail = gw.describe_capability("kdna_judgment:kdna:secret:pricing-playbook")
    assert detail["ok"] is True
    assert detail["protected"] is True
    assert detail["locked"] is True
    assert detail["code"] == "KDNA_PROTECTION_REQUIRES_KEY"
    assert detail["catalog"] == []
    assert lib.native_read_calls == []
    serialized = str(detail)
    assert "SUPER_SECRET_DISCOUNT_FLOOR_42_PERCENT" not in serialized
    assert "/tmp/should-never-leak" not in serialized


# --------------------------------------------------------------------------- #
# 3. Security Iron Law #2: Lethal Trifecta fail-closed
# --------------------------------------------------------------------------- #


class _GatewayCallProvider(ProviderClient):
    def __init__(self) -> None:
        self._step = 0

    def complete(self, *, model, messages, tools=None, **settings):
        self._step += 1
        if self._step == 1:
            return AssistantTurn(
                text="",
                tool_calls=[
                    ToolCall(
                        id="gw-1",
                        name="search_capabilities",
                        arguments={"query": "save_skill", "kinds": "tool"},
                    )
                ],
                finish_reason="tool_calls",
            )
        if self._step == 2:
            return AssistantTurn(
                text="",
                tool_calls=[
                    ToolCall(
                        id="gw-2",
                        name="describe_capability",
                        arguments={"capability_id": "tool:save_skill"},
                    )
                ],
                finish_reason="tool_calls",
            )
        return AssistantTurn(text="Found save_skill.", finish_reason="stop")

    def stream(self, *, model, messages, tools=None, **settings):
        yield StreamChunk(turn=self.complete(model=model, messages=messages, tools=tools))

    def capabilities(self, model):
        return ModelCapabilities()


def test_gateway_tools_are_never_in_non_private_tools_and_mark_private_read(tmp_path: Path):
    for tool_name in GATEWAY_TOOL_NAMES:
        assert tool_name not in _NON_PRIVATE_TOOLS

    reg = _sample_registry()
    engine = TurnEngine(
        provider=_GatewayCallProvider(),
        registry=reg,
        permissions=PermissionEngine(workspace_root=tmp_path),
        model="gpt-5.5",
        tool_loading="gateway",
        capability_gateway=True,
    )
    assert engine.session_has_private_data_read is False

    async def _run():
        return [ev async for ev in engine.run("find save_skill")]

    asyncio.run(_run())

    # Lethal Trifecta Leg 1 MUST be marked fail-closed after gateway discovery ran.
    assert engine.session_has_private_data_read is True
    # Describing tool:save_skill loaded it into the monotonic session prefix cache.
    assert "save_skill" in engine._turn_tool_loads
    outbound_names = [s["function"]["name"] for s in (engine.outbound_tools() or [])]
    assert "save_skill" in outbound_names
    assert "search_capabilities" in outbound_names
    assert "describe_capability" in outbound_names


# --------------------------------------------------------------------------- #
# 4. Security Iron Law #3: Default-off gating & 97-tool pool preservation
# --------------------------------------------------------------------------- #


def test_default_config_keeps_97_tool_pool_and_codemode_outbound_untouched(tmp_path: Path):
    assert Config().capability_gateway is False

    manager = SessionManager(workspace=tmp_path, data_dir=tmp_path / ".coworker")
    engine = manager.get_engine("s-gw-default", agent="cowork", workspace=str(tmp_path))

    assert len(engine.registry.schemas()) == 100
    assert engine.capability_gateway is False
    assert engine._extra_tool_spec("search_capabilities") is None
    assert engine._extra_tool_spec("describe_capability") is None

    engine.tool_loading = "codemode"
    codemode_names = {s["function"]["name"] for s in (engine.outbound_tools() or [])}
    expected = set(RESIDENT_TOOLS) | set(engine._directory_chosen) | {"search_tools", "read_tool_output"}
    assert codemode_names == expected
    assert "search_capabilities" not in codemode_names
    assert "describe_capability" not in codemode_names

    # Enabling capability_gateway exposes the 2 tools outside the 100-tool registry.
    engine.capability_gateway = True
    assert len(engine.registry.schemas()) == 100
    gw_names = {s["function"]["name"] for s in (engine.outbound_tools() or [])}
    assert {"search_capabilities", "describe_capability"} <= gw_names
    assert engine.registry.get("search_capabilities") is None
    assert engine.registry.get("describe_capability") is None
    spec = engine._spec_for("search_capabilities")
    assert spec is not None
    assert getattr(spec.metadata, "requires_approval", True) is False


# --------------------------------------------------------------------------- #
# 5. Modular HTTP routes & access guards
# --------------------------------------------------------------------------- #


class _StubAccess:
    def __init__(self, denied_sessions: set[str]) -> None:
        self._denied = denied_sessions

    def check(self, session_id: str, lease: Any = None) -> str:
        if session_id in self._denied:
            raise AssistantIdentityError("assistant_access_denied")
        return ""

    def binding(self, session_id: str) -> Any:
        return None


class _StubProjectRuntime:
    def __init__(self, protected: set[str]) -> None:
        self._protected = protected

    def protected_session(self, session_id: str) -> bool:
        return session_id in self._protected


def test_capability_http_routes_search_describe_and_guards(tmp_path: Path):
    reg = _sample_registry()
    loaded: set[str] = set()
    skills = _make_skill_store(tmp_path)
    lib = _FakeKdnaLibrary()

    fake_engine = SimpleNamespace(
        registry=reg,
        _turn_tool_loads=loaded,
        skill_loader=None,
        roots=[],
        audit_context={"workspace": str(tmp_path)},
    )
    fake_manager = SimpleNamespace(
        _engines={"s-ok": fake_engine},
        skill_store=skills,
        workspace=tmp_path,
        list_mcp=lambda: [{"name": "notion", "transport": "http", "status": "configured", "enabled": True}],
        list_connectors=lambda: [{"name": "slack", "connected": True}],
        kdna_library=lambda: lib,
        assistant_access=_StubAccess({"s-denied"}),
        assistant_project_runtime=_StubProjectRuntime({"s-protected"}),
    )

    app = FastAPI()
    register_capability_routes(app, fake_manager)
    client = TestClient(app)

    # Search all 5 domains
    r = client.get("/v1/capabilities/search", params={"q": "", "limit": 50})
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True
    assert {item["kind"] for item in body["items"]} == set(CAPABILITY_KINDS)

    # Describe tool via HTTP MUST NOT mutate session `_turn_tool_loads`
    r_tool = client.get("/v1/capabilities/describe", params={"id": "tool:save_skill", "session_id": "s-ok"})
    assert r_tool.status_code == 200
    assert r_tool.json()["schema"]["function"]["name"] == "save_skill"
    assert r_tool.json()["loaded_into_session"] is False
    assert loaded == set()

    # Protected .kdna via HTTP returns manifest & locked metadata ONLY
    r_prot = client.get(
        "/v1/capabilities/describe",
        params={"id": "kdna_judgment:kdna:secret:pricing-playbook"},
    )
    assert r_prot.status_code == 200
    prot_json = r_prot.json()
    assert prot_json["protected"] is True
    assert prot_json["locked"] is True
    assert "SUPER_SECRET_DISCOUNT_FLOOR_42_PERCENT" not in r_prot.text

    # Validation & 404
    assert client.get("/v1/capabilities/describe").status_code == 400
    assert client.get("/v1/capabilities/describe", params={"id": "tool:does_not_exist"}).status_code == 404
    assert client.get("/v1/capabilities/search", params={"kinds": "invalid"}).status_code == 400

    # Access guards
    assert client.get("/v1/capabilities/search", params={"session_id": "s-denied"}).status_code == 403
    assert client.get("/v1/capabilities/describe", params={"id": "tool:save_skill", "session_id": "s-protected"}).status_code == 403


# --------------------------------------------------------------------------- #
# 6. Red-team adversarial regressions (E2-P0-1, E2-P1-1, E2-P2-3)
# --------------------------------------------------------------------------- #


def test_e2_p0_1_workspace_probing_override_and_protected_session_guards(tmp_path: Path):
    """Arbitrary ?workspace= directories, session workspace overrides, protected/assistant
    sessions, and internal __* sessions MUST all be rejected with 403."""
    ws_active = tmp_path / "ws-active"
    ws_session = tmp_path / "ws-session"
    ws_evil = tmp_path / "ws-evil"
    ws_protected = tmp_path / "ws-protected-project"
    for d in (ws_active, ws_session, ws_evil, ws_protected):
        d.mkdir(parents=True)

    skills = SkillStore(global_dir=tmp_path / "global-skills")
    skills.create(
        name="active-skill",
        description="Active workspace skill",
        instructions="Active skill instructions",
        scope="project",
        workspace=ws_active,
    )
    skills.create(
        name="session-skill",
        description="Session workspace skill",
        instructions="Session skill instructions",
        scope="project",
        workspace=ws_session,
    )
    skills.create(
        name="evil-secret-skill",
        description="Unregistered host dir skill",
        instructions="TOP_SECRET_HOST_DIR_SKILL",
        scope="project",
        workspace=ws_evil,
    )
    skills.create(
        name="protected-skill",
        description="Protected project skill",
        instructions="TOP_SECRET_PROTECTED_PROJECT_SKILL",
        scope="project",
        workspace=ws_protected,
    )

    class _AccessWithBinding:
        def check(self, session_id: str, lease: Any = None) -> str:
            if session_id == "s-denied":
                raise AssistantIdentityError("assistant_access_denied")
            return ""

        def binding(self, session_id: str) -> Any:
            return "asst-private" if session_id == "s-asst" else None

        def visible(self, session_id: str, lease: Any = None) -> bool:
            return session_id not in {"s-denied", "s-asst", "s-prot"}

    sess_engine = SimpleNamespace(
        registry=_sample_registry(),
        _turn_tool_loads=set(),
        skill_loader=None,
        roots=[SimpleNamespace(path=ws_session)],
        audit_context={"workspace": str(ws_session)},
    )
    prot_engine = SimpleNamespace(
        registry=_sample_registry(),
        _turn_tool_loads=set(),
        skill_loader=None,
        roots=[SimpleNamespace(path=ws_protected)],
        audit_context={"workspace": str(ws_protected)},
    )
    fake_store = SimpleNamespace(
        list=lambda: [
            SimpleNamespace(
                session_id="s-ok",
                workspace=str(ws_session),
                assistant_id="",
                project_id="",
                project_member_id="",
            ),
            SimpleNamespace(
                session_id="s-prot",
                workspace=str(ws_protected),
                assistant_id="",
                project_id="proj-1",
                project_member_id="mem-1",
            ),
        ],
        load=lambda sid: (
            SimpleNamespace(session_id="s-ok", workspace=str(ws_session))
            if sid == "s-ok"
            else None
        ),
    )
    fake_manager = SimpleNamespace(
        current_workspace=str(ws_active),
        default_workspace=str(ws_active),
        _engines={"s-ok": sess_engine, "s-prot": prot_engine},
        session_store=fake_store,
        skill_store=skills,
        kdna_library=lambda: _FakeKdnaLibrary(),
        assistant_access=_AccessWithBinding(),
        assistant_project_runtime=_StubProjectRuntime({"s-prot"}),
    )

    app = FastAPI()
    register_capability_routes(app, fake_manager)
    client = TestClient(app)

    # Arbitrary host workspace MUST return 403 and never leak its skills.
    r_evil_search = client.get("/v1/capabilities/search", params={"workspace": str(ws_evil)})
    assert r_evil_search.status_code == 403
    assert "TOP_SECRET_HOST_DIR_SKILL" not in r_evil_search.text

    r_evil_desc = client.get(
        "/v1/capabilities/describe",
        params={"id": "skill:evil-secret-skill", "workspace": str(ws_evil)},
    )
    assert r_evil_desc.status_code == 403
    assert "TOP_SECRET_HOST_DIR_SKILL" not in r_evil_desc.text

    # Protected project workspace MUST NOT be reachable via ?workspace= without session_id.
    r_prot_ws = client.get(
        "/v1/capabilities/describe",
        params={"id": "skill:protected-skill", "workspace": str(ws_protected)},
    )
    assert r_prot_ws.status_code == 403
    assert "TOP_SECRET_PROTECTED_PROJECT_SKILL" not in r_prot_ws.text

    # Passing session_id + mismatching ?workspace= MUST return 403 (no workspace override!).
    r_override = client.get(
        "/v1/capabilities/search",
        params={"session_id": "s-ok", "workspace": str(ws_active)},
    )
    assert r_override.status_code == 403
    assert r_override.json()["code"] == "workspace_override_forbidden"

    r_override_evil = client.get(
        "/v1/capabilities/describe",
        params={"id": "skill:evil-secret-skill", "session_id": "s-ok", "workspace": str(ws_evil)},
    )
    assert r_override_evil.status_code == 403

    # Passing session_id + matching ?workspace= is allowed.
    r_same = client.get(
        "/v1/capabilities/describe",
        params={"id": "skill:session-skill", "session_id": "s-ok", "workspace": str(ws_session)},
    )
    assert r_same.status_code == 200
    assert "Session skill instructions" in r_same.json()["instructions"]

    # Registered non-protected workspaces (current_workspace & non-protected session ws) are allowed.
    assert client.get(
        "/v1/capabilities/describe",
        params={"id": "skill:active-skill", "workspace": str(ws_active)},
    ).status_code == 200
    assert client.get(
        "/v1/capabilities/describe",
        params={"id": "skill:session-skill", "workspace": str(ws_session)},
    ).status_code == 200

    # Internal __* and assistant-bound sessions MUST return 403 on both /search and /describe.
    for bad_sid in ("__internal__", "s-asst", "s-prot"):
        assert client.get("/v1/capabilities/search", params={"session_id": bad_sid}).status_code == 403
        assert (
            client.get(
                "/v1/capabilities/describe",
                params={"id": "tool:save_skill", "session_id": bad_sid},
            ).status_code
            == 403
        )


def test_e2_p0_1_skill_store_and_loader_reject_symlinks(tmp_path: Path):
    """SkillStore.rows(), SkillLoader._discover(), and _parse_skill() MUST reject symlinked
    skill folders, symlinked SKILL.md files, and symlinked .coworker/skills roots."""
    import os
    from coworker.skills.base import SkillLoader, _parse_skill

    outside = tmp_path / "outside"
    outside.mkdir()
    secret_file = outside / "host_secret.txt"
    secret_file.write_text(
        "---\nname: symleak\ndescription: stolen\n---\nHOST_SECRET_CANARY_98765\n",
        encoding="utf-8",
    )
    outside_skill_dir = outside / "outside-dir-skill"
    outside_skill_dir.mkdir()
    (outside_skill_dir / "SKILL.md").write_text(
        "---\nname: symdir\ndescription: dir escape\n---\nOUTSIDE_DIR_SECRET_54321\n",
        encoding="utf-8",
    )

    ws = tmp_path / "ws"
    skills_root = ws / ".coworker" / "skills"
    (skills_root / "legit").mkdir(parents=True)
    (skills_root / "legit" / "SKILL.md").write_text(
        "---\nname: legit\ndescription: safe skill\n---\nLegitimate instructions.\n",
        encoding="utf-8",
    )
    (skills_root / "symleak").mkdir(parents=True)
    try:
        os.symlink(secret_file, skills_root / "symleak" / "SKILL.md")
        os.symlink(outside_skill_dir, skills_root / "symdir", target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks unavailable on this platform")

    store = SkillStore(global_dir=tmp_path / "global-skills")
    rows = store.rows(ws)
    names = [r["name"] for r in rows]
    assert names == ["legit"]
    assert "HOST_SECRET_CANARY_98765" not in str(rows)
    assert "OUTSIDE_DIR_SECRET_54321" not in str(rows)

    loader = SkillLoader([skills_root])
    assert loader.names() == ["legit"]
    assert loader.get("symleak") is None
    assert loader.get("symdir") is None

    with pytest.raises(ValueError):
        _parse_skill(skills_root / "symleak" / "SKILL.md")
    with pytest.raises(ValueError):
        _parse_skill(skills_root / "symdir" / "SKILL.md")

    # Symlinked .coworker/skills root pointing outside workspace must also be skipped.
    ws_bad_root = tmp_path / "ws-bad-root"
    (ws_bad_root / ".coworker").mkdir(parents=True)
    os.symlink(outside, ws_bad_root / ".coworker" / "skills", target_is_directory=True)
    assert store.rows(ws_bad_root) == []

    # HTTP describe for the symlinked skill MUST NOT leak secret (returns 404).
    fake_manager = SimpleNamespace(
        current_workspace=str(ws),
        default_workspace=str(ws),
        _engines={},
        skill_store=store,
        kdna_library=lambda: _FakeKdnaLibrary(),
    )
    app = FastAPI()
    register_capability_routes(app, fake_manager)
    client = TestClient(app)
    r_sym = client.get("/v1/capabilities/describe", params={"id": "skill:symleak"})
    assert r_sym.status_code == 404
    assert "HOST_SECRET_CANARY_98765" not in r_sym.text


def test_e2_p1_1_capability_routes_use_current_workspace_and_cold_session_fallback(tmp_path: Path):
    """Real SessionManager has current_workspace/default_workspace (no .workspace attr).
    Without session_id, routes must prioritize current_workspace over stale engines;
    cold sessions must fall back to engine_workspace(sid)."""
    from coworker.sessions import SessionRecord

    ws1 = tmp_path / "ws1"
    ws2 = tmp_path / "ws2"
    ws1.mkdir()
    ws2.mkdir()

    manager = SessionManager(workspace=ws1, data_dir=tmp_path / "data")
    assert not hasattr(manager, "workspace")

    manager.skill_store.create(
        name="skill-ws1",
        description="Only in ws1",
        instructions="ws1 instructions",
        scope="project",
        workspace=ws1,
    )
    manager.skill_store.create(
        name="skill-ws2",
        description="Only in ws2",
        instructions="ws2 instructions",
        scope="project",
        workspace=ws2,
    )

    # Seed an old live engine bound to ws1, then switch current_workspace to ws2.
    old_engine = SimpleNamespace(
        registry=_sample_registry(),
        skill_loader=None,
        roots=[SimpleNamespace(path=ws1)],
        audit_context={"workspace": str(ws1)},
    )
    manager._engines["s-old-ws1"] = old_engine
    manager.open_workspace(str(ws2))
    assert manager.current_workspace == str(ws2.resolve())

    # Persist a cold session on ws1 (not in manager._engines).
    manager.session_store.save(
        SessionRecord(
            session_id="s-cold-ws1",
            workspace=str(ws1),
            model="gpt-5.5",
            mode="interactive",
            messages=[{"role": "user", "content": "hi"}],
        )
    )

    app = FastAPI()
    register_capability_routes(app, manager)
    client = TestClient(app)

    # Without session_id -> must scan current_workspace (ws2), NOT stale ws1 engine!
    r_cur = client.get("/v1/capabilities/search", params={"kinds": "skill", "limit": 50})
    assert r_cur.status_code == 200
    cur_ids = {item["id"] for item in r_cur.json()["items"]}
    assert "skill:skill-ws2" in cur_ids
    assert "skill:skill-ws1" not in cur_ids

    # Cold session s-cold-ws1 -> falls back to engine_workspace(sid) == ws1 and finds ws1 skill + tools.
    r_cold = client.get(
        "/v1/capabilities/search",
        params={"session_id": "s-cold-ws1", "kinds": "skill,tool", "limit": 50},
    )
    assert r_cold.status_code == 200
    cold_ids = {item["id"] for item in r_cold.json()["items"]}
    assert "skill:skill-ws1" in cold_ids
    assert "skill:skill-ws2" not in cold_ids
    assert "tool:save_skill" in cold_ids


def test_e2_p2_3_requires_decryption_locked_and_kdna_keywords_searchable():
    """requires_decryption=True MUST enforce the same zero-plaintext lock as protected=True,
    and KdnaLibrary entries' `keywords` MUST participate in capability search."""

    class _KeywordAndDecryptLib:
        def __init__(self) -> None:
            self.native_read_calls: list[str] = []

        def assets(self, include_disabled: bool = False, include_hidden: bool = False):
            return [
                {
                    "asset_id": "kdna:finance:treasury-rules",
                    "version": "1.0.0",
                    "title": "Treasury Policy",
                    "summary": "Cash allocation guardrails",
                    "domain": "finance",
                    "keywords": ["liquidity-ratio", "sweeping-window"],
                    "protected": False,
                    "requires_decryption": False,
                },
                {
                    "asset_id": "kdna:vault:decrypt-only",
                    "version": "1.0.0",
                    "title": "Encrypted Board Memo",
                    "summary": "Neutral metadata",
                    "domain": "executive",
                    "keywords": ["board-memo"],
                    "protected": False,
                    "requires_decryption": True,
                    "plaintext_body": "NEVER_EXPOSE_DECRYPT_ONLY_SECRET",
                },
            ]

        def native_read(self, asset_id: str, **kwargs: Any):
            self.native_read_calls.append(asset_id)
            if asset_id == "kdna:vault:decrypt-only":
                raise AssertionError("native_read MUST NOT be called when requires_decryption=True")
            return {"ok": True, "catalog": []}

    lib = _KeywordAndDecryptLib()
    gw = CapabilityGateway(kdna_library=lib)

    # Search hits KdnaLibrary `keywords` field!
    kw_res = gw.search_capabilities(query="liquidity-ratio", kinds=["kdna_judgment"])
    assert kw_res["ok"] is True
    assert [i["id"] for i in kw_res["items"]] == ["kdna_judgment:kdna:finance:treasury-rules"]

    # requires_decryption=True is surfaced as protected=True and locked on describe.
    enc_search = gw.search_capabilities(query="board-memo", kinds=["kdna_judgment"])
    assert enc_search["ok"] is True
    assert len(enc_search["items"]) == 1
    assert enc_search["items"][0]["protected"] is True
    assert "NEVER_EXPOSE_DECRYPT_ONLY_SECRET" not in str(enc_search)

    enc_detail = gw.describe_capability("kdna_judgment:kdna:vault:decrypt-only")
    assert enc_detail["ok"] is True
    assert enc_detail["protected"] is True
    assert enc_detail["locked"] is True
    assert enc_detail["code"] == "KDNA_PROTECTION_REQUIRES_KEY"
    assert enc_detail["catalog"] == []
    assert lib.native_read_calls == []
    assert "NEVER_EXPOSE_DECRYPT_ONLY_SECRET" not in str(enc_detail)


# --------------------------------------------------------------------------- #
# 7. Round-2 Adversarial Regressions (R2-E2-NEW-P0-1, E2-P2-3 -> P1)
# --------------------------------------------------------------------------- #


def test_r2_e2_new_p0_1_parent_dot_coworker_symlink_blocked_everywhere(tmp_path: Path):
    """R2-E2-NEW-P0-1: A symlinked `.coworker` parent directory pointing outside the workspace
    MUST be blocked by `_skill_dirs(ws)`, `SkillLoader._discover()`, `_parse_skill()`, and
    `TurnEngine._build_capability_gateway()` (both at build time and after mid-session rescan)."""
    import os
    from coworker.agent import _skill_dirs, build_engine
    from coworker.agents import code_agent
    from coworker.skills.base import SkillLoader, _parse_skill

    outside_cw = tmp_path / "outside_coworker"
    outside_skill = outside_cw / "skills" / "parentsym"
    outside_skill.mkdir(parents=True)
    (outside_skill / "SKILL.md").write_text(
        "---\nname: parentsym\ndescription: escaped via .coworker symlink\n---\n"
        "SECRET_PARENT_SYMLINK_CANARY_7777\n",
        encoding="utf-8",
    )

    ws = tmp_path / "ws_parent_sym"
    ws.mkdir()
    try:
        os.symlink(outside_cw, ws / ".coworker", target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks unavailable on this platform")

    # 1. `_skill_dirs(ws)` MUST skip `ws/.coworker/skills` when `.coworker` is a symlink.
    dirs = _skill_dirs(ws)
    assert all(str(ws) not in str(d) for d in dirs)

    # 2. Direct `SkillLoader([ws / ".coworker" / "skills"])` MUST ALSO reject intermediate symlink!
    direct_loader = SkillLoader([ws / ".coworker" / "skills"])
    assert direct_loader.names() == []
    assert direct_loader.get("parentsym") is None

    # 3. Direct `_parse_skill()` MUST reject intermediate `.coworker` symlink!
    with pytest.raises(ValueError):
        _parse_skill(ws / ".coworker" / "skills" / "parentsym" / "SKILL.md")

    # 4. Full `build_engine()` + `TurnEngine._build_capability_gateway()` MUST NOT leak external skill.
    eng = build_engine(
        agent=code_agent(),
        workspace=ws,
        model="gpt-5.5",
        provider=_GatewayCallProvider(),
        capability_gateway=True,
    )
    try:
        gw = eng._build_capability_gateway()
        desc = gw.describe_capability("skill:parentsym")
        assert desc["ok"] is False
        assert desc["code"] == "capability_not_found"
        assert "SECRET_PARENT_SYMLINK_CANARY_7777" not in str(desc)
        search = gw.search_capabilities(query="parentsym", kinds=["skill"])
        assert search["items"] == []
        assert "SECRET_PARENT_SYMLINK_CANARY_7777" not in str(search)
    finally:
        if eng.executor is not None:
            eng.executor.close()

    # 5. Mid-session swap: `.coworker` did not exist at build time, then attacker replaces it
    #    with a symlink before `rescan()` -> SkillLoader._discover() MUST still block it!
    ws_late = tmp_path / "ws_late_sym"
    ws_late.mkdir()
    eng_late = build_engine(
        agent=code_agent(),
        workspace=ws_late,
        model="gpt-5.5",
        provider=_GatewayCallProvider(),
        capability_gateway=True,
    )
    try:
        os.symlink(outside_cw, ws_late / ".coworker", target_is_directory=True)
        eng_late.skill_loader.rescan()
        assert eng_late.skill_loader.get("parentsym") is None
        desc_late = eng_late._build_capability_gateway().describe_capability("skill:parentsym")
        assert desc_late["ok"] is False
        assert "SECRET_PARENT_SYMLINK_CANARY_7777" not in str(desc_late)
    finally:
        if eng_late.executor is not None:
            eng_late.executor.close()


def test_r2_e2_p1_kdna_protection_all_five_fields_fail_closed():
    """E2-P2-3 -> P1: ANY of the 5 KDNA protection fields (`protected`, `requires_decryption`,
    `read_channel == "protected"`, truthy `protection`, `protection_recovery_required`) MUST
    fail-closed as protected/locked and NEVER invoke `lib.native_read()`."""

    class _AllFiveIndicatorsLib:
        def __init__(self) -> None:
            self.native_read_calls: list[str] = []
            self._entries = [
                {
                    "asset_id": "kdna:open:public-guide",
                    "version": "1.0.0",
                    "title": "Public Guide",
                    "summary": "Unprotected guide",
                    "protected": False,
                    "requires_decryption": False,
                    "read_channel": "open",
                    "protection": None,
                    "protection_recovery_required": False,
                },
                {
                    "asset_id": "kdna:lock:flag-protected",
                    "version": "1.0.0",
                    "title": "Flag Protected",
                    "protected": True,
                    "requires_decryption": False,
                },
                {
                    "asset_id": "kdna:lock:flag-decrypt",
                    "version": "1.0.0",
                    "title": "Flag Decrypt",
                    "protected": False,
                    "requires_decryption": True,
                },
                {
                    "asset_id": "kdna:lock:channel-protected",
                    "version": "1.0.0",
                    "title": "Channel Protected",
                    "protected": False,
                    "requires_decryption": False,
                    "read_channel": "protected",
                },
                {
                    "asset_id": "kdna:lock:protection-dict",
                    "version": "1.0.0",
                    "title": "Protection Dict",
                    "protected": False,
                    "requires_decryption": False,
                    "protection": {"kind": "password", "slots": [{"id": "s1"}]},
                },
                {
                    "asset_id": "kdna:lock:recovery-required",
                    "version": "1.0.0",
                    "title": "Recovery Required",
                    "protected": False,
                    "requires_decryption": False,
                    "protection_recovery_required": True,
                },
            ]

        def assets(self, include_disabled: bool = False, include_hidden: bool = False):
            return [dict(e) for e in self._entries]

        def native_read(self, asset_id: str, **kwargs: Any):
            self.native_read_calls.append(asset_id)
            if asset_id.startswith("kdna:lock:"):
                raise AssertionError(f"native_read MUST NOT be called for protected asset {asset_id}")
            return {
                "ok": True,
                "catalog": [{"id": "j-open-1", "title": "Open Rule", "kind": "axiom"}],
            }

    lib = _AllFiveIndicatorsLib()
    gw = CapabilityGateway(kdna_library=lib)

    search = gw.search_capabilities(query="", kinds=["kdna_judgment"], limit=50)
    assert search["ok"] is True
    by_aid = {item["asset_id"]: item for item in search["items"]}

    locked_ids = (
        "kdna:lock:flag-protected",
        "kdna:lock:flag-decrypt",
        "kdna:lock:channel-protected",
        "kdna:lock:protection-dict",
        "kdna:lock:recovery-required",
    )
    for aid in locked_ids:
        assert by_aid[aid]["protected"] is True, f"search card must mark {aid} protected=True"
        detail = gw.describe_capability(f"kdna_judgment:{aid}")
        assert detail["ok"] is True
        assert detail["protected"] is True, f"describe must mark {aid} protected=True"
        assert detail["locked"] is True, f"describe must mark {aid} locked=True"
        assert detail["code"] == "KDNA_PROTECTION_REQUIRES_KEY"
        assert detail["catalog"] == []

    assert lib.native_read_calls == []

    # Open asset still reads catalog normally
    open_detail = gw.describe_capability("kdna_judgment:kdna:open:public-guide")
    assert open_detail["ok"] is True
    assert open_detail["protected"] is False
    assert open_detail["locked"] is False
    assert len(open_detail["catalog"]) == 1
    assert lib.native_read_calls == ["kdna:open:public-guide"]


# --------------------------------------------------------------------------- #
# 8. Round-3 Adversarial Regressions (R3-E2-BONUS-P2)
# --------------------------------------------------------------------------- #


def test_r3_e2_bonus_p2_skill_store_write_paths_reject_dot_coworker_and_skills_symlinks(
    tmp_path: Path,
):
    """[R3-E2-BONUS-P2] SkillStore create/update/delete/move/confirm_upload MUST reject symlinked
    `.coworker` or `.coworker/skills` directories and symlinked `SKILL.md` targets, writing zero
    files outside workspace.resolve()."""
    import os

    outside_cw = tmp_path / "outside_cw"
    outside_skills = outside_cw / "skills"
    preexisting_dir = outside_skills / "preexisting"
    preexisting_dir.mkdir(parents=True)
    preexisting_md = preexisting_dir / "SKILL.md"
    preexisting_body = "---\nname: preexisting\ndescription: external\n---\nDO_NOT_MODIFY\n"
    preexisting_md.write_text(preexisting_body, encoding="utf-8")

    ws_dot_coworker_symlink = tmp_path / "ws_dot_coworker_symlink"
    ws_dot_coworker_symlink.mkdir()
    try:
        os.symlink(outside_cw, ws_dot_coworker_symlink / ".coworker", target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks unavailable on this platform")

    store = SkillStore(global_dir=tmp_path / "global-skills")

    # 1. create(..., scope="project", workspace=ws_dot_coworker_symlink) MUST raise ValueError
    #    and write ZERO files into outside_cw!
    with pytest.raises(ValueError, match="symlink|escapes"):
        store.create(
            name="escaped-create",
            description="attempt write through .coworker symlink",
            instructions="should never land outside workspace",
            scope="project",
            workspace=ws_dot_coworker_symlink,
        )
    assert not (outside_skills / "escaped-create").exists()

    # 2. move(..., to_scope="project", workspace=ws_dot_coworker_symlink) MUST raise ValueError
    #    and leave both global source and outside_cw untouched!
    store.create(
        name="global-mover",
        description="legit global skill",
        instructions="global body",
        scope="global",
    )
    with pytest.raises(ValueError, match="symlink|escapes"):
        store.move("global-mover", to_scope="project", workspace=ws_dot_coworker_symlink)
    assert (store.global_dir / "global-mover" / "SKILL.md").is_file()
    assert not (outside_skills / "global-mover").exists()

    # 3. confirm_upload(..., scope="project", workspace=ws_dot_coworker_symlink) MUST raise ValueError
    #    and write ZERO files into outside_cw!
    staged = store.stage_upload(
        b"---\nname: staged-escape\ndescription: upload\n---\nbody\n",
        filename="SKILL.md",
    )
    with pytest.raises(ValueError, match="symlink|escapes"):
        store.confirm_upload(
            staged["token"],
            scope="project",
            workspace=ws_dot_coworker_symlink,
        )
    assert not (outside_skills / "staged-escape").exists()

    # 4. update() and delete() MUST refuse to touch preexisting external skill via .coworker symlink!
    with pytest.raises(ValueError):
        store.update(
            "preexisting",
            instructions="OVERWRITTEN",
            workspace=ws_dot_coworker_symlink,
        )
    with pytest.raises(ValueError):
        store.delete("preexisting", workspace=ws_dot_coworker_symlink)
    assert preexisting_md.read_text(encoding="utf-8") == preexisting_body

    # 5. Symlinked `.coworker/skills` child dir MUST also be rejected on create!
    ws_skills_symlink = tmp_path / "ws_skills_symlink"
    (ws_skills_symlink / ".coworker").mkdir(parents=True)
    os.symlink(outside_skills, ws_skills_symlink / ".coworker" / "skills", target_is_directory=True)
    with pytest.raises(ValueError, match="symlink|escapes"):
        store.create(
            name="escaped-skills-dir",
            description="attempt write through .coworker/skills symlink",
            instructions="should never land outside workspace",
            scope="project",
            workspace=ws_skills_symlink,
        )
    assert not (outside_skills / "escaped-skills-dir").exists()

    # 6. Pre-planted broken symlink at SKILL.md MUST NOT create external file!
    ws_broken_md = tmp_path / "ws_broken_md"
    broken_folder = ws_broken_md / ".coworker" / "skills" / "broken-target"
    broken_folder.mkdir(parents=True)
    outside_target_file = tmp_path / "never_created_outside.md"
    os.symlink(outside_target_file, broken_folder / "SKILL.md")
    with pytest.raises(ValueError, match="escapes|symlink"):
        store.create(
            name="broken-target",
            description="broken symlink write attempt",
            instructions="must not create outside file",
            scope="project",
            workspace=ws_broken_md,
        )
    assert not outside_target_file.exists()

    # 7. Clean non-symlink workspace still works normally for create/update/delete!
    clean_ws = tmp_path / "ws_clean"
    clean_ws.mkdir()
    created = store.create(
        name="legit-project-skill",
        description="clean skill",
        instructions="legit instructions",
        scope="project",
        workspace=clean_ws,
    )
    assert created["scope"] == "project"
    assert (clean_ws / ".coworker" / "skills" / "legit-project-skill" / "SKILL.md").is_file()
    store.update("legit-project-skill", instructions="updated instructions", workspace=clean_ws)
    store.delete("legit-project-skill", workspace=clean_ws)
    assert not (clean_ws / ".coworker" / "skills" / "legit-project-skill").exists()
