"""Verify REST readiness, consent, and registration for the workspace MCP bridge."""

import json
import os
import stat
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "kdna-work"))

from fastapi.testclient import TestClient  # noqa: E402

from coworker import kdna_mcp  # noqa: E402
from coworker.server.app import create_app  # noqa: E402
from coworker.server.manager import SessionManager  # noqa: E402


def check(cond: bool, label: str) -> None:
    print(f"  [{'PASS' if cond else 'FAIL'}] {label}")
    if not cond:
        raise SystemExit(f"FAILED: {label}")


def write_stdio_fixture(path: Path, tool_names: tuple[str, ...]) -> None:
    """Advertise only the supplied tools through the real stdio discovery path."""
    tools = [
        {"name": name, "description": "Synthetic conformance fixture", "inputSchema": {"type": "object"}}
        for name in tool_names
    ]
    path.write_text(
        "const tools = " + json.dumps(tools) + ";\n" + """
import { createInterface } from "node:readline";
const input = createInterface({ input: process.stdin });
input.on("line", line => {
  const request = JSON.parse(line);
  if (request.id === undefined) return;
  const reply = { jsonrpc: "2.0", id: request.id };
  if (request.method === "initialize") {
    reply.result = {
      protocolVersion: request.params.protocolVersion,
      capabilities: { tools: {} },
      serverInfo: { name: "conformance-fixture", version: "0.0.0" },
    };
  } else if (request.method === "tools/list") {
    reply.result = { tools };
  } else {
    reply.error = { code: -32601, message: "Method unavailable" };
  }
  process.stdout.write(JSON.stringify(reply) + "\\n");
});
""",
        encoding="utf-8",
    )


def verify(client: TestClient, workspace: Path, state: Path) -> None:
    readiness = client.get("/v1/kdna/mcp/readiness")
    check(readiness.status_code == 200, "readiness returns HTTP 200")
    report = readiness.json()
    checks = report["checks"]
    check({"node_runtime", "server_available", "kdna_cli", "workspace_root"} <= checks.keys(),
          "readiness reports the entry, runtime, CLI, and workspace")
    check(checks["workspace_root"]["ok"] is True, "workspace root is accepted")
    check(report["registry_version"] == kdna_mcp.ASSET_MCP_VERSION, "published version is reported")
    check(report["installable"] is False and checks["server_available"]["ok"] is False,
          "a published file server does not enable the workspace bridge")

    host_base = state / "kdna-host" / "instance"
    host = client.post("/v1/kdna/mcp/host-dir", json={"base": str(host_base)})
    check(host.status_code == 200, "host preparation returns HTTP 200")
    prepared = host.json()
    check(Path(prepared["host_dir"]) == host_base.resolve(), "the requested host directory was prepared")
    check(stat.S_IMODE(host_base.stat().st_mode) == 0o700, "host directory is mode 0700")
    consent = Path(prepared["consent_file"])
    check(not prepared["consent_exists"] and not consent.exists(), "host preparation creates no consent file")
    check("host-consent" in prepared["note"], "host preparation points to the CLI broker")

    def install() -> dict:
        response = client.post("/v1/kdna/mcp/install", json={
            "workspace_root": str(workspace),
            "consent_file": str(consent),
        })
        check(response.status_code == 200, "install reports its result")
        return response.json()

    def configured() -> bool:
        response = client.get("/v1/kdna/mcp/status")
        check(response.status_code == 200, "status returns HTTP 200")
        status = response.json()
        check(status["server_name"] == kdna_mcp.DEFAULT_SERVER_NAME, "status reports the expected server name")
        return status["configured"]

    # A consent file does not authorize a different server contract.
    consent.write_text("{}", encoding="utf-8")
    refusal = install()
    reason = checks["server_available"]["detail"]
    check(refusal["ok"] is False and refusal["error"] == reason,
          "the installation refusal matches the readiness reason")
    check("file-bound MCP template" in reason and kdna_mcp.ASSET_MCP_VERSION in reason,
          "the refusal directs the operator to the pinned file-server setup")
    check(not configured(), "the registry-only path writes no MCP entry")

    entry = state / "workspace-fixture.mjs"
    write_stdio_fixture(entry, kdna_mcp.ASSET_READ_TOOLS)
    os.environ[kdna_mcp.ENV_SERVER_BIN] = str(entry)
    refusal = install()
    check(refusal["ok"] is False and "workspace bridge tools" in refusal["error"],
          "the workspace route rejects a local server advertising file tools")
    check(not configured(), "the tool mismatch writes no MCP entry")

    write_stdio_fixture(entry, kdna_mcp.KDNA_MCP_TOOLS)
    consent.unlink()
    refusal = install()
    check(refusal["ok"] is False and "host-consent" in refusal["error"],
          "a compatible local entry still requires broker consent")
    check(Path(refusal["expected_consent_file"]) == consent.resolve(), "the refusal identifies the consent path")
    check(not configured(), "missing consent writes no MCP entry")

    consent.write_text("{}", encoding="utf-8")
    result = install()
    check(result["ok"] is True, "the compatible local entry can be installed with consent")
    config = result["config"]
    check(config["args"] == [str(entry)] and config["requires_approval"] is True,
          "registration keeps the explicit entry and the approval requirement")
    check(config["include_tools"] == list(kdna_mcp.KDNA_MCP_TOOLS), "registration allows only the workspace tools")
    check(config["env"]["KDNA_MCP_WORKSPACE_ROOT"] == str(workspace), "registration binds the selected workspace")
    check(configured(), "the installed server is reported by status")


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="kdna-mcp-rest-") as directory:
        root = Path(directory).resolve()
        state, workspace = root / "state", root / "workspace"
        state.mkdir(mode=0o700)
        workspace.mkdir(mode=0o700)
        with patch.dict(os.environ, {"COWORKER_API_TOKEN": "", "COWORKER_STATE_DIR": str(state)}):
            os.environ.pop(kdna_mcp.ENV_SERVER_BIN, None)
            app = create_app(SessionManager(workspace=workspace))
            # Registry state is informational. Keep this test independent of npm availability.
            with patch.object(kdna_mcp, "_npm_registry_version", return_value=kdna_mcp.ASSET_MCP_VERSION):
                with TestClient(app) as client:
                    verify(client, workspace, state)
    print("ALL MCP BRIDGE REST TESTS PASSED")


if __name__ == "__main__":
    main()
