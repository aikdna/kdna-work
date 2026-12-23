"""Pytest coverage for KDNA MCP 0.9.2+ / 0.9.4 4-tool surface & backward compatibility.

Exercises both unit-level allowlist checks (`coworker.kdna_mcp.verify_tools`),
repository template (`kdna-mcp.template.json`), and end-to-end REST verification
(`POST /v1/kdna/mcp/verify`) through `SessionManager.mcp_tools()` against a live
stdio MCP fixture advertising the slimmed 4-tool surface (`kdna.catalog`,
`kdna.read`, `kdna.diff`, `kdna.propose`) as well as the legacy 13-tool surface.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from coworker import kdna_mcp
from coworker.mcp.config import put_global_server
from coworker.server.app import create_app
from coworker.server.manager import SessionManager

REPO_ROOT = Path(__file__).resolve().parents[2]
TEMPLATE_PATH = REPO_ROOT / "kdna-mcp.template.json"


def _write_stdio_mcp_fixture(path: Path, tool_names: tuple[str, ...]) -> None:
    tools = [
        {
            "name": name,
            "description": f"Synthetic MCP fixture tool {name}",
            "inputSchema": {"type": "object", "properties": {}},
        }
        for name in tool_names
    ]
    path.write_text(
        "const tools = " + json.dumps(tools) + ";\n"
        + """
import { createInterface } from "node:readline";
const input = createInterface({ input: process.stdin });
input.on("line", (line) => {
  const request = JSON.parse(line);
  if (request.id === undefined) return;
  const reply = { jsonrpc: "2.0", id: request.id };
  if (request.method === "initialize") {
    reply.result = {
      protocolVersion: request.params.protocolVersion,
      capabilities: { tools: {} },
      serverInfo: { name: "kdna-mcp-fixture", version: "0.10.0" },
    };
  } else if (request.method === "tools/list") {
    reply.result = { tools };
  } else if (request.method === "tools/call") {
    reply.result = {
      content: [{ type: "text", text: JSON.stringify({ ok: true, tool: request.params?.name }) }],
    };
  } else {
    reply.error = { code: -32601, message: "Method unavailable" };
  }
  process.stdout.write(JSON.stringify(reply) + "\\n");
});
""",
        encoding="utf-8",
    )


def test_template_matches_slim_4_tool_surface_and_verifies():
    template = json.loads(TEMPLATE_PATH.read_text(encoding="utf-8"))
    entry = template["mcpServers"]["kdna"]
    assert entry["type"] == "stdio"
    assert entry["command"] == "npx"
    assert f"{kdna_mcp.MCP_NPM_PACKAGE}@{kdna_mcp.ASSET_MCP_VERSION}" in entry["args"]
    assert entry["include_tools"] == ["kdna.catalog", "kdna.read", "kdna.diff", "kdna.propose"]
    assert entry["requires_approval"] is True
    assert entry["enabled"] is True

    result = kdna_mcp.verify_tools(entry["include_tools"])
    assert result["ok"] is True
    assert result["expected"] == sorted(kdna_mcp.ASSET_READ_TOOLS_SLIM)


@pytest.mark.parametrize(
    "tool_set",
    [
        kdna_mcp.ASSET_READ_TOOLS_SLIM,
        kdna_mcp.ASSET_READ_TOOLS_EXTENDED,
        kdna_mcp.ASSET_READ_TOOLS,
        kdna_mcp._LEGACY_ASSET_READ_TOOLS,
        kdna_mcp._LEGACY_SINGLE_ASSET_READ_TOOLS,
        kdna_mcp.KDNA_MCP_TOOLS,
    ],
)
def test_verify_tools_accepts_slim_092_093_and_backward_compat_surfaces(tool_set):
    res = kdna_mcp.verify_tools(list(tool_set))
    assert res["ok"] is True


def test_verify_tools_rejects_extra_or_missing_tools_on_slim_surface():
    assert kdna_mcp.verify_tools([*kdna_mcp.ASSET_READ_TOOLS_SLIM, "kdna.unexpected"])["ok"] is False
    assert kdna_mcp.verify_tools(["kdna.catalog", "kdna.read"])["ok"] is False


@pytest.mark.skipif(shutil.which("node") is None, reason="node runtime required for stdio MCP e2e")
@pytest.mark.parametrize(
    ("advertised", "include_tools", "expected_count"),
    [
        (
            kdna_mcp.ASSET_READ_TOOLS_SLIM,
            list(kdna_mcp.ASSET_READ_TOOLS_SLIM),
            4,
        ),
        (
            kdna_mcp.ASSET_READ_TOOLS_EXTENDED,
            list(kdna_mcp.ASSET_READ_TOOLS_EXTENDED),
            13,
        ),
        (
            kdna_mcp.ASSET_READ_TOOLS_EXTENDED,
            list(kdna_mcp.ASSET_READ_TOOLS_SLIM),
            4,
        ),
    ],
)
def test_e2e_rest_verify_accepts_4_tool_092_093_and_13_tool_servers(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    advertised: tuple[str, ...],
    include_tools: list[str],
    expected_count: int,
):
    state = tmp_path / "state"
    workspace = tmp_path / "workspace"
    state.mkdir(mode=0o700)
    workspace.mkdir(mode=0o700)

    fixture = tmp_path / "mcp-fixture.mjs"
    _write_stdio_mcp_fixture(fixture, advertised)

    monkeypatch.setenv("COWORKER_STATE_DIR", str(state))
    monkeypatch.setenv("COWORKER_API_TOKEN", "")

    put_global_server(
        "kdna",
        {
            "type": "stdio",
            "command": shutil.which("node"),
            "args": [str(fixture)],
            "include_tools": include_tools,
            "requires_approval": True,
            "enabled": True,
        },
    )

    app = create_app(SessionManager(workspace=workspace, data_dir=state))
    with TestClient(app) as client:
        resp = client.post("/v1/kdna/mcp/verify", json={"server_name": "kdna"})
        assert resp.status_code == 200
        body = resp.json()
        assert body["ok"] is True
        assert body["connected"] is True
        assert body["boundary"]["ok"] is True
        assert len(body["tools"]) == expected_count
        assert sorted(t["name"] for t in body["tools"]) == sorted(include_tools)
