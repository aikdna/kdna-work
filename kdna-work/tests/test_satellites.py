"""Tests for satellite app discovery + mounting (plan P1-W2, §D5).

Covers: manifest discovery, schema version negotiation (D5.6), absent safety (D5.2),
zero-satellite full function, and fault isolation — one broken satellite never breaks the
session or the healthy ones.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from coworker.satellites import (
    discover_satellites,
    load_satellite_mcp_servers,
    satellite_config_path,
)
from coworker.secrets import SecretStore
from coworker.server.app import create_app
from coworker.server.manager import SessionManager


def _write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")


NESTED_MANIFEST = {
    "schema": "satellite.app-manifest@0.1.0",
    "app": {
        "id": "sat-a",
        "name": "Satellite A",
        "version": "0.2.0",
        "description": "deterministic engine",
    },
    "protocol": {
        "mcp": {"entry": "sat-a-mcp", "transport": "stdio", "toolPrefix": "sat-a."}
    },
    "workflow": {"stages": [{"id": "source", "label": "Source", "gate": "manual"}]},
}

FLAT_MANIFEST = {
    "schema": "satellite.app-manifest@0.1.0",
    "app": {
        "id": "sat-b",
        "name": "Satellite B",
        "version": "0.1.0",
        "description": "render engine",
    },
    "protocol": {"transport": "mcp-stdio", "toolPrefix": "sat-b."},
}


def _registry(tmp_path, satellites, monkeypatch):
    monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path / "state"))
    _write_json(tmp_path / "state" / "satellites.json", {"satellites": satellites})
    return tmp_path


# -- discovery + version negotiation -------------------------------------------
def test_discover_known_schemas_both_shapes(tmp_path, monkeypatch):
    _registry(
        tmp_path,
        [
            {
                "manifest": str(tmp_path / "a.app-manifest.json"),
                "mcp": {"command": "sat-a-mcp", "cwd": str(tmp_path)},
            },
            {
                "manifest": str(tmp_path / "b.app-manifest.json"),
                "mcp": {"command": "node", "args": ["b.js"], "cwd": str(tmp_path)},
            },
        ],
        monkeypatch,
    )
    _write_json(tmp_path / "a.app-manifest.json", NESTED_MANIFEST)
    _write_json(tmp_path / "b.app-manifest.json", FLAT_MANIFEST)

    apps = {a.id: a for a in discover_satellites()}
    assert apps["sat-a"].schema_ok and apps["sat-a"].tool_prefix == "sat-a."
    assert apps["sat-a"].mcp_entry == "sat-a-mcp"
    assert apps["sat-a"].transport == "stdio"
    assert apps["sat-a"].workflow[0]["id"] == "source"
    # pre-generalization baseline still parses, and its flat toolPrefix is read.
    assert apps["sat-b"].schema_ok and apps["sat-b"].tool_prefix == "sat-b."
    assert apps["sat-b"].transport == "mcp-stdio"

    servers = {s.name: s for s in load_satellite_mcp_servers(secrets=SecretStore())}
    assert servers["sat-a"].command == "sat-a-mcp" and servers["sat-a"].transport == "stdio"
    assert servers["sat-b"].command == "node" and servers["sat-b"].args == ["b.js"]


def test_discover_surfaces_workflow_name_entry_and_full_stages(tmp_path, monkeypatch):
    # R2: workflow.name / entryStage / produces / requires / description are
    # surfaced (not dropped) — the W-8a stage machine consumes them.
    manifest = {
        **NESTED_MANIFEST,
        "app": {**NESTED_MANIFEST["app"], "id": "sat-c"},
        "workflow": {
            "name": "Presentation Authoring",
            "entryStage": "source",
            "stages": [
                {"id": "source", "label": "Source", "gate": "manual",
                 "description": "collect", "produces": ["source-material"],
                 "requires": []},
                {"id": "export", "label": "Export", "gate": "approval",
                 "description": "ship", "produces": ["pptx"],
                 "requires": ["source-material"]},
            ],
        },
    }
    _registry(
        tmp_path,
        [{"manifest": str(tmp_path / "c.app-manifest.json"),
          "mcp": {"command": "sat-c-mcp"}}],
        monkeypatch,
    )
    _write_json(tmp_path / "c.app-manifest.json", manifest)
    app = discover_satellites()[0]
    assert app.workflow_name == "Presentation Authoring"
    assert app.entry_stage == "source"
    assert app.workflow[0]["produces"] == ["source-material"]
    assert app.workflow[0]["description"] == "collect"
    assert app.workflow[1]["requires"] == ["source-material"]
    assert app.to_dict()["workflowName"] == "Presentation Authoring"
    assert app.to_dict()["entryStage"] == "source"


def test_unknown_schema_degrades_gracefully(tmp_path, monkeypatch):
    _registry(
        tmp_path,
        [
            {
                "manifest": str(tmp_path / "future.app-manifest.json"),
                "mcp": {"command": "future-mcp"},
            }
        ],
        monkeypatch,
    )
    _write_json(
        tmp_path / "future.app-manifest.json",
        {**NESTED_MANIFEST, "schema": "satellite.app-manifest@0.9.0"},
    )

    apps = discover_satellites()
    assert len(apps) == 1
    app = apps[0]
    assert app.schema_ok is False
    assert "0.9.0" in app.schema_error
    # D5.6: never hard-parse an unknown version — it is simply not mounted.
    assert load_satellite_mcp_servers(secrets=SecretStore()) == []


def test_missing_schema_coordinate_degrades(tmp_path, monkeypatch):
    _registry(
        tmp_path,
        [{"manifest": str(tmp_path / "noschema.app-manifest.json"), "mcp": {"command": "x"}}],
        monkeypatch,
    )
    _write_json(tmp_path / "noschema.app-manifest.json", {**NESTED_MANIFEST, "schema": ""})
    app = discover_satellites()[0]
    assert app.schema_ok is False and "schema coordinate" in app.schema_error


def test_unreadable_manifest_degrades_without_raising(tmp_path, monkeypatch):
    _registry(
        tmp_path,
        [{"manifest": str(tmp_path / "missing.app-manifest.json"), "mcp": {"command": "x"}}],
        monkeypatch,
    )
    apps = discover_satellites()
    assert len(apps) == 1
    assert apps[0].schema_ok is False and "not readable" in apps[0].schema_error


# -- absent safety (D5.2) ------------------------------------------------------
def test_no_config_means_zero_satellites(tmp_path, monkeypatch):
    monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path / "state"))
    assert discover_satellites() == []
    assert load_satellite_mcp_servers(secrets=SecretStore()) == []


def test_disabled_or_commandless_satellite_not_mounted(tmp_path, monkeypatch):
    _registry(
        tmp_path,
        [
            {
                "manifest": str(tmp_path / "a.app-manifest.json"),
                "mcp": {"command": "ok-mcp"},
            },
            {
                "manifest": str(tmp_path / "b.app-manifest.json"),
                "mcp": {"command": "off-mcp", "disabled": True},
            },
            {
                "manifest": str(tmp_path / "c.app-manifest.json"),
                # no mcp block → discovered but not mountable
            },
        ],
        monkeypatch,
    )
    _write_json(tmp_path / "a.app-manifest.json", NESTED_MANIFEST)
    _write_json(
        tmp_path / "b.app-manifest.json", {**NESTED_MANIFEST, "app": {**NESTED_MANIFEST["app"], "id": "sat-b"}}
    )
    _write_json(
        tmp_path / "c.app-manifest.json", {**NESTED_MANIFEST, "app": {**NESTED_MANIFEST["app"], "id": "sat-c"}}
    )

    apps = discover_satellites()
    assert {a.id for a in apps} == {"sat-a", "sat-b", "sat-c"}
    mounted = {s.name for s in load_satellite_mcp_servers(secrets=SecretStore())}
    assert mounted == {"sat-a"}


# -- REST presentation ---------------------------------------------------------
def test_satellites_endpoint_presents_discovered_apps(tmp_path, monkeypatch):
    _registry(
        tmp_path,
        [
            {
                "manifest": str(tmp_path / "a.app-manifest.json"),
                "mcp": {"command": "sat-a-mcp"},
            },
            {
                "manifest": str(tmp_path / "future.app-manifest.json"),
                "mcp": {"command": "future-mcp"},
            },
        ],
        monkeypatch,
    )
    _write_json(tmp_path / "a.app-manifest.json", NESTED_MANIFEST)
    _write_json(
        tmp_path / "future.app-manifest.json",
        {
            **NESTED_MANIFEST,
            "schema": "satellite.app-manifest@0.9.0",
            "app": {**NESTED_MANIFEST["app"], "id": "sat-future"},
        },
    )
    manager = SessionManager(data_dir=tmp_path / "data")
    client = TestClient(create_app(manager))

    res = client.get("/v1/satellites").json()["satellites"]
    by_id = {s["id"]: s for s in res}
    assert by_id["sat-a"]["present"] is True
    assert by_id["sat-a"]["mounted"] is False
    assert by_id["sat-a"]["execution_source"] == "mcp_config_only"
    assert by_id["sat-a"]["mcp"]["toolPrefix"] == "sat-a."
    assert by_id["sat-a"]["status"] == "available"
    # Unknown schema: still presented (so the UI can explain), but degraded.
    future = [s for s in res if s["schema_error"]]
    assert future and future[0]["present"] is False
    assert future[0]["status"] == "degraded"


# -- fault isolation (D5.2) ----------------------------------------------------
@pytest.mark.asyncio
async def test_manifest_cannot_mount_and_configured_failure_is_isolated(tmp_path, monkeypatch):
    _registry(
        tmp_path,
        [
            {
                "manifest": str(tmp_path / "a.app-manifest.json"),
                "mcp": {"command": "crash-a"},
            },
            {
                "manifest": str(tmp_path / "b.app-manifest.json"),
                "mcp": {"command": "ok-b"},
            },
        ],
        monkeypatch,
    )
    _write_json(tmp_path / "a.app-manifest.json", NESTED_MANIFEST)
    _write_json(
        tmp_path / "b.app-manifest.json",
        {**NESTED_MANIFEST, "app": {**NESTED_MANIFEST["app"], "id": "sat-b"}},
    )

    manager = SessionManager(data_dir=tmp_path / "data")
    from coworker.mcp.config import put_global_server

    # Historical manifests alone never create executable tools.
    assert await manager.prepare_mcp_tools("manifest-only", workspace=str(tmp_path)) == []
    put_global_server("sat-a", {"command": "crash-a", "trust": "trusted"})
    put_global_server("sat-b", {"command": "ok-b", "trust": "trusted"})

    class _FakeConn:
        tools = [SimpleNamespace(name="tool_b", description="b", inputSchema={"type": "object"})]

    async def _ensure(server, *, interactive: bool = False):
        if server.name == "sat-a":
            raise RuntimeError("satellite crashed on connect")
        return _FakeConn()

    monkeypatch.setattr(manager.mcp, "ensure", _ensure)

    tools = await manager.prepare_mcp_tools("configured", workspace=str(tmp_path))
    # Only the healthy satellite's tool is mounted; the crashing one is skipped, no raise.
    assert [t.__name__ for t in tools] == ["mcp__sat-b__tool_b"]
    assert "sat-a" in manager._mcp_errors
