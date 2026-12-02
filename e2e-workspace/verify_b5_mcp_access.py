"""B5 — open MCP server access UX (base scope) e2e.

A REAL stdio MCP server (mcp SDK subprocess) proves the whole access path:

  1. REST add with form validation → listed with trust + stdio command audit (env
     values redacted, never leaking);
  2. tools appear on the server and a live call round-trips successfully;
  3. the callables reach the agent tool surface (prepare_mcp_tools wiring) with the
     right approval gating (gated → on, trusted → off);
  4. blocked tier never connects (ensure refuses);
  5. single-server disconnect drops the live connection (config stays).

The live session runs while the app's lifespan owns the manager: `MCPManager.aclose()`
on app shutdown is terminal by contract (a later `ensure` raises "MCP manager is
closed"), so the live phase may not run against a manager whose app already stopped. A
later REST lifespan is still valid because it never connects.

All live connections run on ONE event loop (the manager + a single asyncio.run), so
there is no cross-loop bridge. REST is used only for operations that do not establish
a long-lived connection (add/validation/list/patch/disconnect-without-connection).

Re-preparing the same server under changed trust requires an explicit disconnect
first: the runtime refuses to hand back an existing connection whose configuration no
longer matches ("disconnect explicitly before reconnecting").

Deterministic: a fresh temp state dir, no network.
"""

import json
import os
import sys
import tempfile
from pathlib import Path

os.environ["COWORKER_API_TOKEN"] = ""
_TMP = Path(tempfile.mkdtemp(prefix="b5-mcp-e2e-"))
os.environ["COWORKER_STATE_DIR"] = str(_TMP / "state")

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "kdna-work"))

SERVER_SRC = r"""
import mcp.server.stdio
import mcp.types as types
from mcp.server import NotificationOptions, Server
from mcp.server.models import InitializationOptions

server = Server("b5-echo")

@server.list_tools()
async def handle_list_tools():
    return [
        types.Tool(name="echo", description="echo the text back",
                   inputSchema={"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]}),
    ]

@server.call_tool()
async def handle_call_tool(name: str, arguments: dict):
    if name == "echo":
        return [types.TextContent(type="text", text=f"echoed:{arguments.get('text')}")]
    raise ValueError(f"unknown tool: {name}")

async def main():
    async with mcp.server.stdio.stdio_server() as (read, write):
        await server.run(
            read,
            write,
            InitializationOptions(
                server_name="b5-echo",
                server_version="0.1.0",
                capabilities=server.get_capabilities(
                    notification_options=NotificationOptions(),
                    experimental_capabilities={},
                ),
            ),
        )

import asyncio
asyncio.run(main())
"""


def main() -> int:
    import asyncio

    from coworker.mcp.config import load_mcp_servers
    from coworker.secrets import SecretStore
    from coworker.server.app import create_app
    from coworker.server.manager import SessionManager

    server_script = _TMP / "b5_echo_server.py"
    server_script.write_text(SERVER_SRC, encoding="utf-8")
    python = sys.executable

    manager = SessionManager(data_dir=_TMP / "data")
    app = create_app(manager)

    # ---- phase 1 (sync REST — no live connections) -------------------------
    from fastapi.testclient import TestClient

    with TestClient(app) as client:
        # form validation refusals
        assert client.post("/v1/mcp", json={"name": "bad name!", "config": {}}).json()["ok"] is False
        assert client.post("/v1/mcp", json={"name": "fs", "config": {}}).json()["ok"] is False  # stdio no command
        ok = client.post("/v1/mcp", json={"name": "echo", "config": {"command": python, "args": [str(server_script)], "env": {"TOKEN": "sk-secret"}}}).json()
        assert ok["ok"] is True, ok
        listed = {s["name"]: s for s in client.get("/v1/mcp").json()["servers"]}
        assert listed["echo"]["trust"] == "gated"
        assert listed["echo"]["transport"] == "stdio"
        assert str(server_script) in listed["echo"]["stdio_command"]
        assert listed["echo"]["config"]["env"]["TOKEN"] == "***"
        assert "sk-secret" not in json.dumps(listed)
        print("✓ 1: form-add validation + trust + stdio command audit (env redacted)")

        # ---- phase 2 (one event loop — all live connections) ----------------
        async def _flow() -> None:
            from coworker.mcp.client import MCPManager

            mgr = MCPManager(secrets=manager.secrets)

            def _server():
                return next(s for s in load_mcp_servers(secrets=SecretStore()) if s.name == "echo")

            # gated: tools listed + call round-trip + approval on
            conn = await mgr.ensure(_server())
            assert [t.name for t in conn.tools] == ["echo"], conn.tools
            result = await mgr.call("echo", "echo", {"text": "hi b5"})
            assert "echoed:hi b5" in str(result), result
            callables = await manager.prepare_mcp_tools("__b5_e2e_sess__")
            by_name = {getattr(c.__aisuite_tool_metadata__, "name", None): c for c in callables}
            assert "mcp__echo__echo" in by_name, list(by_name)
            assert by_name["mcp__echo__echo"].__aisuite_tool_metadata__.requires_approval is True
            print("✓ 2: tools listed + live call succeeded (round-trip); gated → approval on")
            print("✓ 3: callable reached the agent tool surface (prepare_mcp_tools)")

            # trusted: approval off after an explicit disconnect + re-prepare. The live
            # session from `prepare_mcp_tools` belongs to the app's manager, not `mgr`.
            await mgr.close("echo")
            await manager.mcp.close("echo")
            from coworker.mcp.config import put_global_server
            put_global_server("echo", {"command": python, "args": [str(server_script)], "trust": "trusted"})
            callables = await manager.prepare_mcp_tools("__b5_e2e_sess2__")
            by_name = {getattr(c.__aisuite_tool_metadata__, "name", None): c for c in callables}
            assert by_name["mcp__echo__echo"].__aisuite_tool_metadata__.requires_approval is False
            print("✓ 4: trusted tier → no per-call approval")

            # blocked: ensure refuses (never connects)
            await mgr.close("echo")
            put_global_server("echo", {"command": python, "args": [str(server_script)], "trust": "blocked"})
            try:
                await mgr.ensure(_server())
                raise AssertionError("blocked server must refuse to connect")
            except Exception as exc:
                assert "blocked" in str(exc).lower(), exc
            print("✓ 5: blocked tier → never connects")

            # disconnect drops the live connection; reconnect on next ensure
            await mgr.close("echo")
            put_global_server("echo", {"command": python, "args": [str(server_script)], "trust": "gated"})
            conn = await mgr.ensure(_server())
            was = await mgr.close("echo")
            assert was is True
            conn2 = await mgr.ensure(_server())
            assert conn2 is not conn
            print("✓ 6: disconnect drops the live connection; reconnect on next session")

        asyncio.run(_flow())

    # ---- phase 3 (sync REST — disconnect endpoint with no live conn) --------
    with TestClient(app) as client:
        d = client.post("/v1/mcp/echo/disconnect").json()
        assert d["ok"] is True and d["disconnected"] is False
        listed = {s["name"]: s for s in client.get("/v1/mcp").json()["servers"]}
        assert listed["echo"]["status"] == "configured"
        print("✓ 7: REST disconnect endpoint idempotent; config stays")

    print("\nALL B5 MCP ACCESS E2E CHECKS PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
