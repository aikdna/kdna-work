"""Standalone smoke test for the KDNA MCP install helper (coworker/kdna_mcp.py).

Runs WITHOUT Node, the real KDNA MCP server, or the OpenWorker MCP/secrets stack: it stubs
the deferred `put_global_server` import so `install()` can be exercised in isolation. Covers
the normative KDNA constraints the helper enforces:
  * workspace-root validation (exists / dir / not symlink / not HOME / not fs-root / absolute)
  * exact three-tool enumeration (never a wildcard)
  * required env vars present
  * stdio command shape for node vs npx
  * install() writes through the (stubbed) global store
  * preset_snippet produces valid, pasteable JSON

Usage: python3 tests/test_kdna_mcp.py
"""

from __future__ import annotations

import json
import sys
import tempfile
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if not (sys.path and str(ROOT) in [str(p) for p in sys.path]):
    sys.path.insert(0, str(ROOT))

from coworker import kdna_mcp as K  # noqa: E402
from coworker.kdna_mcp import KdnaMcpConfigError  # noqa: E402


def _with_global_store_stub(fn):
    """Run ``fn(captured)`` with ``coworker.mcp.config`` pointed at a stub, then restore.

    The stub is scoped to the standalone run and always restored afterwards, so a pytest
    collection that imports this module (it holds no ``test_*`` functions, it is a plain
    smoke script) cannot leak a fake ``coworker.mcp.config`` into other modules' imports.
    """
    captured: dict[str, dict] = {}
    mcp_pkg = types.ModuleType("coworker.mcp")
    mcp_config = types.ModuleType("coworker.mcp.config")

    def put_global_server(name, config):
        captured[name] = config

    mcp_config.put_global_server = put_global_server
    mcp_pkg.config = mcp_config
    saved = {
        "coworker.mcp": sys.modules.get("coworker.mcp"),
        "coworker.mcp.config": sys.modules.get("coworker.mcp.config"),
    }
    sys.modules["coworker.mcp"] = mcp_pkg
    sys.modules["coworker.mcp.config"] = mcp_config
    try:
        return fn(captured)
    finally:
        for name, module in saved.items():
            if module is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = module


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
    _with_global_store_stub(_run_checks)
    print("\n" + "=" * 50)
    print("ALL CHECKS PASSED ✅")


def _run_checks(captured: dict[str, dict]) -> None:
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

        print("\n3. npx variant")
        cfg_npx = K.build_server_config(
            workspace_root=ws, server_bin="", consent_file=str(consent), use_npx=True
        )
        check(cfg_npx["command"] == "npx", "npx command")
        check(cfg_npx["args"] == ["--yes", "@aikdna/kdna-mcp-server"], "npx args")

        print("\n4. install() registers through the (stubbed) global store")
        captured.clear()
        out = K.install(
            workspace_root=ws,
            server_bin=str(server_bin),
            consent_file=str(consent),
            server_name="kdna",
        )
        check("kdna" in captured, "server registered under 'kdna'")
        check(captured["kdna"] == out, "returned config == written config")
        expect_error(lambda: K.install(workspace_root=ws, consent_file=str(consent)),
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
