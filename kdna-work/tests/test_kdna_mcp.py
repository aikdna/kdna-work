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
            K, "_npm_registry_version", return_value="0.11.0"
        ):
            readiness = K.assess_readiness(ws)
        check(not readiness["installable"] and not readiness["use_npx"],
              "workspace readiness does not offer the published file-bound server")
        check(readiness["registry_version"] == "0.11.0" and K.ASSET_MCP_VERSION == "0.11.0",
              "ASSET_MCP_VERSION tracks 0.11.0")
        check(len(K.ASSET_READ_TOOLS_SLIM) == 4
              and K.verify_tools(list(K.ASSET_READ_TOOLS_SLIM))["ok"],
              "slimmed 0.9.2/0.9.3/0.9.4 4-tool set verifies (catalog/read/diff/propose)")
        check(
            set(K.ASSET_READ_TOOLS_SLIM) == {"kdna.catalog", "kdna.read", "kdna.diff", "kdna.propose"},
            "slimmed 4-tool set contains exact canonical tools",
        )
        check(not K.verify_tools([*K.ASSET_READ_TOOLS_SLIM, "extra"])["ok"],
              "0.9.2/0.9.3/0.9.4 4-tool set with an extra tool fails verification")
        check(not K.verify_tools(["kdna.catalog", "kdna.read"])["ok"],
              "partial 2-tool subset fails verification")
        check(K.verify_tools(list(K.ASSET_READ_TOOLS))["ok"], "legacy file-bound 0.8.11 10-tool set verifies (incl. overview)")
        check("kdna.overview" in K.ASSET_READ_TOOLS and "kdna.overview_all" in K.ASSET_READ_TOOLS,
              "0.8.11 overview tools included")
        check(len(K.ASSET_READ_TOOLS_EXTENDED) == 13
              and K.verify_tools(list(K.ASSET_READ_TOOLS_EXTENDED))["ok"],
              "backward-compat 0.9.0/0.9.1 13-tool set verifies (incl. diff/propose/reload)")
        check(
            {"kdna.diff", "kdna.propose", "kdna.reload"} <= set(K.ASSET_READ_TOOLS_EXTENDED),
            "0.9.0/0.9.1 diff/propose/reload tools included",
        )
        check(K.verify_tools(list(K._LEGACY_ASSET_READ_TOOLS))["ok"], "legacy 0.8.x 8-tool subset verifies")
        check(K.verify_tools(list(K._LEGACY_SINGLE_ASSET_READ_TOOLS))["ok"], "legacy 0.8.7 7-tool subset verifies")
        check(not K.verify_tools([*K.ASSET_READ_TOOLS, "extra"])["ok"],
              "file-bound tool set with an extra tool fails verification")
        check(not K.verify_tools([*K.ASSET_READ_TOOLS_EXTENDED, "extra"])["ok"],
              "0.9.0/0.9.1 13-tool set with an extra tool fails verification")
        for ver in ("0.9.0", "0.9.1", "0.9.2", "0.9.3", "0.9.4", "0.10.0", "0.10.1", "0.10.2", "0.10.3", "0.11.0", "0.12.0", "1.0.0"):
            package.write_text(json.dumps({"name": K.MCP_NPM_PACKAGE, "version": ver}))
            expect_error(
                lambda: K.build_server_config(workspace_root=ws, server_bin=str(server_bin), consent_file=consent),
                f"{ver} asset server entry also requires the file-bound configuration",
            )
            with patch.dict(os.environ, {K.ENV_SERVER_BIN: str(server_bin)}), patch.object(
                K, "_npm_registry_version", return_value=ver
            ):
                readiness_v = K.assess_readiness(ws)
            check(
                not readiness_v["installable"]
                and readiness_v["registry_version"] == ver
                and K.ASSET_MCP_VERSION == "0.11.0",
                f"assess_readiness accepts live npm {ver} while preserving template pin {K.ASSET_MCP_VERSION}",
            )
        template_path = ROOT.parent / "kdna-mcp.template.json"
        template = json.loads(template_path.read_text(encoding="utf-8"))
        tpl_kdna = template["mcpServers"]["kdna"]
        check(f"{K.MCP_NPM_PACKAGE}@{K.ASSET_MCP_VERSION}" in tpl_kdna["args"],
              "kdna-mcp.template.json pins ASSET_MCP_VERSION")
        check(tpl_kdna["include_tools"] == list(K.ASSET_READ_TOOLS_SLIM),
              "kdna-mcp.template.json enumerates the slimmed 4-tool surface")
        check(K.verify_tools(tpl_kdna["include_tools"])["ok"],
              "kdna-mcp.template.json include_tools passes verify_tools")
        check(tpl_kdna["requires_approval"] is True,
              "kdna-mcp.template.json keeps requires_approval enabled")
        package.unlink()

        print("\n4. install() registers through the (stubbed) global store")
        captured.clear()
        install_options = dict(workspace_root=ws, server_bin=str(server_bin), consent_file=consent)
        expect_error(lambda: asyncio.run(K.install(**install_options)), "missing processing consent rejected")
        consent.parent.mkdir()
        consent.touch()  # Discovery is stubbed. This only tests the presence check.
        advertised[:] = K.ASSET_READ_TOOLS_SLIM
        expect_error(
            lambda: asyncio.run(K.install(**install_options)),
            "discovery rejects a 4-tool 0.9.2/0.9.3/0.9.4 file-bound tool set before writing the legacy config",
        )
        check(not captured, "no server written after failed 4-tool discovery")
        advertised[:] = K.ASSET_READ_TOOLS
        expect_error(
            lambda: asyncio.run(K.install(**install_options)),
            "discovery rejects a legacy file-bound tool set before writing the legacy config",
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


def test_is_asset_server_accepts_semver_ge_080(tmp_path: Path) -> None:
    """_is_asset_server accepts any stable SemVer >= 0.8.0 (including 0.11.0, 0.12.0, 1.0.0)."""
    entry = tmp_path / "pkg" / "bin" / "kdna-mcp.mjs"
    entry.parent.mkdir(parents=True)
    entry.write_text("// stub", encoding="utf-8")
    pkg_json = entry.parent.parent / "package.json"

    for ver in ("0.8.0", "0.8.11", "0.9.4", "0.10.0", "0.11.0", "0.12.0", "0.99.5", "1.0.0", "2.1.0"):
        pkg_json.write_text(json.dumps({"name": K.MCP_NPM_PACKAGE, "version": ver}), encoding="utf-8")
        assert K._is_asset_server(entry) is True, f"expected {ver} to be accepted"


def test_is_asset_server_rejects_pre_080_malformed_or_prerelease_versions(tmp_path: Path) -> None:
    """_is_asset_server rejects < 0.8.0, prereleases, malformed, or non-numeric versions."""
    entry = tmp_path / "pkg" / "bin" / "kdna-mcp.mjs"
    entry.parent.mkdir(parents=True)
    entry.write_text("// stub", encoding="utf-8")
    pkg_json = entry.parent.parent / "package.json"

    for bad_ver in ("0.7.9", "0.7.0", "0.0.1", "0.12.0-rc.1", "0.08.0", "0.8", "0.8.0.1", "v0.12.0", "abc", "", None, 123):
        pkg_json.write_text(json.dumps({"name": K.MCP_NPM_PACKAGE, "version": bad_ver}), encoding="utf-8")
        assert K._is_asset_server(entry) is False, f"expected {bad_ver!r} to be rejected"

    # Unrelated package name is rejected even with valid version.
    pkg_json.write_text(json.dumps({"name": "@other/pkg", "version": "0.12.0"}), encoding="utf-8")
    assert K._is_asset_server(entry) is False

    # Bundled template default pin stays aligned with vendored runtime 0.11.0.
    assert K.ASSET_MCP_VERSION == "0.11.0"


def test_kdna_mcp_smoke_suite() -> None:
    _with_mcp_stubs(_run_checks)


if __name__ == "__main__":
    main()
