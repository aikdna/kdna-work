"""Standalone smoke test for the KDNA MCP install helper (coworker/kdna_mcp.py).

Runs without Node or a live server by stubbing MCP discovery and the global store. Covers
the normative KDNA constraints the helper enforces:
  * workspace-root validation (exists / dir / not symlink / not HOME / not fs-root / absolute)
  * exact three-tool enumeration (never a wildcard)
  * required env vars present
  * rejection of the published file-bound server by the workspace bridge
  * install() writes through the (stubbed) global store
  * preset_snippet produces valid, pasteable JSON

Usage: python3 tests/test_kdna_mcp.py
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
import types
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if not (sys.path and str(ROOT) in [str(p) for p in sys.path]):
    sys.path.insert(0, str(ROOT))

from coworker import kdna_mcp as K  # noqa: E402
from coworker.kdna_mcp import KdnaMcpConfigError  # noqa: E402


def _with_mcp_stubs(fn):
    """Keep in-process discovery and registrations local to the smoke run."""
    captured: dict[str, dict] = {}
    advertised = list(K.KDNA_MCP_TOOLS)

    class FakeManager:
        async def tools(self, server):
            assert server.command == "node"
            return [types.SimpleNamespace(name=name) for name in advertised]

        async def aclose(self):
            pass

    modules = {
        "coworker.mcp": types.ModuleType("coworker.mcp"),
        "coworker.mcp.client": types.ModuleType("coworker.mcp.client"),
        "coworker.mcp.config": types.ModuleType("coworker.mcp.config"),
    }
    modules["coworker.mcp.client"].MCPManager = FakeManager
    modules["coworker.mcp.config"].MCPServerDef = types.SimpleNamespace
    modules["coworker.mcp.config"].put_global_server = captured.__setitem__
    with patch.dict(sys.modules, modules):
        return fn(captured, advertised)


def check(cond: bool, label: str) -> None:
    print(f"  [{'PASS' if cond else 'FAIL'}] {label}")
    if not cond:
        raise SystemExit(f"FAILED: {label}")


def expect_error(fn, label: str) -> None:
    try:
        fn()
    except KdnaMcpConfigError:
        print(f"  [PASS] {label}")
        return
    raise SystemExit(f"FAILED (no error raised): {label}")


def main() -> None:
    _with_mcp_stubs(_run_checks)
    print("\n" + "=" * 50)
    print("ALL CHECKS PASSED ✅")


def _run_checks(captured: dict[str, dict], advertised: list[str]) -> None:
    print("KDNA MCP install-helper smoke test")
    print("=" * 50)

    with tempfile.TemporaryDirectory() as tmp:
        ws = Path(tmp) / "project"
        ws.mkdir()
        consent = Path(tmp) / "host" / "processing-consent.json"
        server_bin = Path(tmp) / "kdna-skills" / "mcp-server" / "bin" / "kdna-mcp.mjs"
        server_bin.parent.mkdir(parents=True)
        server_bin.write_text("// stub")

        print("\n1. Workspace-root validation")
        check(K.validate_workspace_root(ws) == ws.resolve(), "valid dir resolves")
        expect_error(lambda: K.validate_workspace_root(ws / "missing"),
                     "nonexistent path rejected")
        expect_error(lambda: K.validate_workspace_root(server_bin),
                     "non-directory rejected")
        expect_error(lambda: K.validate_workspace_root("/"), "filesystem root rejected")
        expect_error(lambda: K.validate_workspace_root(Path.home()), "HOME rejected")
        link = Path(tmp) / "link"
        link.symlink_to(ws)
        expect_error(lambda: K.validate_workspace_root(link), "symlink rejected")

        print("\n2. Server config: exact three-tool enumeration + required env")
        cfg = K.build_server_config(
            workspace_root=ws,
            server_bin=str(server_bin),
            consent_file=str(consent),
        )
        check(cfg["type"] == "stdio", "stdio transport")
        check(cfg["command"] == "node", "node command for local bin")
        check(cfg["args"] == [str(server_bin.resolve())], "args point at the bin")
        check(cfg["include_tools"] == list(K.KDNA_MCP_TOOLS),
              "include_tools == the three normative tools")
        check(len(cfg["include_tools"]) == 3, "exactly three tools (no wildcard)")
        env = cfg["env"]
        check(env["KDNA_MCP_WORKSPACE_ROOT"] == str(ws.resolve()), "WORKSPACE_ROOT set")
        check(env["KDNA_MCP_HOST_ID"] == "kdna-work", "HOST_ID default")
        check(env["KDNA_MCP_HOST_PROCESSING_CONSENT_FILE"] == str(consent.resolve()),
              "CONSENT_FILE set")
        check(cfg["requires_approval"] is True, "approval-gated by default")

        print("\n3. The published file-bound server and legacy workspace bridge")
        expect_error(
            lambda: K.build_server_config(
                workspace_root=ws, server_bin="", consent_file=consent, use_npx=True
            ),
            "npm installation rejected by the legacy workspace bridge",
        )
        package = server_bin.parent.parent / "package.json"
        package.write_text(json.dumps({"name": K.MCP_NPM_PACKAGE, "version": "0.8.11"}))
        expect_error(
            lambda: K.build_server_config(workspace_root=ws, server_bin=str(server_bin), consent_file=consent),
            "published 0.8.11 entry requires the file-bound configuration",
        )
        with patch.dict(os.environ, {K.ENV_SERVER_BIN: str(server_bin)}), patch.object(
            K, "_npm_registry_version", return_value="0.8.11"
        ):
            readiness = K.assess_readiness(ws)
        check(not readiness["installable"] and not readiness["use_npx"],
              "workspace readiness does not offer the published file-bound server")
        check(readiness["registry_version"] == "0.8.11" and K.ASSET_MCP_VERSION == "0.8.11",
              "ASSET_MCP_VERSION tracks 0.8.11")
        check(K.verify_tools(list(K.ASSET_READ_TOOLS))["ok"], "file-bound 0.8.11 tool set verifies (incl. overview)")
        check("kdna.overview" in K.ASSET_READ_TOOLS and "kdna.overview_all" in K.ASSET_READ_TOOLS,
              "0.8.11 overview tools included")
        check(len(K.ASSET_READ_TOOLS_EXTENDED) == 13
              and K.verify_tools(list(K.ASSET_READ_TOOLS_EXTENDED))["ok"],
              "forward-compat 0.9.0 13-tool set verifies (incl. diff/propose/reload)")
        check(
            {"kdna.diff", "kdna.propose", "kdna.reload"} <= set(K.ASSET_READ_TOOLS_EXTENDED),
            "0.9.0 diff/propose/reload tools included",
        )
        check(K.verify_tools(list(K._LEGACY_ASSET_READ_TOOLS))["ok"], "legacy 0.8.x 8-tool subset verifies")
        check(K.verify_tools(list(K._LEGACY_SINGLE_ASSET_READ_TOOLS))["ok"], "legacy 0.8.7 7-tool subset verifies")
        check(not K.verify_tools([*K.ASSET_READ_TOOLS, "extra"])["ok"],
              "file-bound tool set with an extra tool fails verification")
        check(not K.verify_tools([*K.ASSET_READ_TOOLS_EXTENDED, "extra"])["ok"],
              "0.9.0 13-tool set with an extra tool fails verification")
        package.write_text(json.dumps({"name": K.MCP_NPM_PACKAGE, "version": "0.9.0"}))
        expect_error(
            lambda: K.build_server_config(workspace_root=ws, server_bin=str(server_bin), consent_file=consent),
            "0.9.0 asset server entry also requires the file-bound configuration",
        )
        with patch.dict(os.environ, {K.ENV_SERVER_BIN: str(server_bin)}), patch.object(
            K, "_npm_registry_version", return_value="0.9.0"
        ):
            readiness_090 = K.assess_readiness(ws)
        check(
            not readiness_090["installable"]
            and readiness_090["registry_version"] == "0.9.0"
            and K.ASSET_MCP_VERSION == "0.8.11",
            "assess_readiness accepts live npm 0.9.0 while preserving 0.8.11 template pin",
        )
        package.write_text(json.dumps({"name": K.MCP_NPM_PACKAGE, "version": "0.9.1"}))
        expect_error(
            lambda: K.build_server_config(workspace_root=ws, server_bin=str(server_bin), consent_file=consent),
            "0.9.1 asset server entry also requires the file-bound configuration",
        )
        with patch.dict(os.environ, {K.ENV_SERVER_BIN: str(server_bin)}), patch.object(
            K, "_npm_registry_version", return_value="0.9.1"
        ):
            readiness_091 = K.assess_readiness(ws)
        check(
            not readiness_091["installable"]
            and readiness_091["registry_version"] == "0.9.1"
            and K.ASSET_MCP_VERSION == "0.8.11",
            "assess_readiness accepts live npm 0.9.1 while preserving 0.8.11 template pin",
        )
        package.unlink()

        print("\n4. install() registers through the (stubbed) global store")
        captured.clear()
        install_options = dict(workspace_root=ws, server_bin=str(server_bin), consent_file=consent)
        expect_error(lambda: asyncio.run(K.install(**install_options)), "missing processing consent rejected")
        consent.parent.mkdir()
        consent.touch()  # Discovery is stubbed. This only tests the presence check.
        advertised[:] = K.ASSET_READ_TOOLS
        expect_error(
            lambda: asyncio.run(K.install(**install_options)),
            "discovery rejects a file-bound tool set before writing the legacy config",
        )
        check(not captured, "no server written after failed discovery")
        advertised[:] = K.KDNA_MCP_TOOLS
        out = asyncio.run(K.install(**install_options))
        check("kdna" in captured, "server registered under 'kdna'")
        check(captured["kdna"] == out, "returned config == written config")
        expect_error(lambda: asyncio.run(K.install(workspace_root=ws, consent_file=consent)),
                     "install without server_bin (and no npx) rejected")

        print("\n5. preset_snippet is valid, pasteable JSON")
        snippet = K.preset_snippet(
            workspace_root=str(ws),
            server_bin=str(server_bin),
            consent_file=str(consent),
        )
        parsed = json.loads(snippet)
        check("kdna" in parsed["mcpServers"], "snippet has the kdna server")
        check(parsed["mcpServers"]["kdna"]["include_tools"] == list(K.KDNA_MCP_TOOLS),
              "snippet enumerates the three tools")


if __name__ == "__main__":
    main()
