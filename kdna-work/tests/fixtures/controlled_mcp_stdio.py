"""Local test provider, not a production engine. MCP SDK stdio only."""
import asyncio
import json
import os
from pathlib import Path
import sys
import time

run_root = Path(sys.argv[1]).resolve()
if run_root != Path.cwd().resolve():
    raise RuntimeError("Fixture output must be its isolated cwd")
label = sys.argv[2]
log_path = run_root / (label + ".jsonl")


def record(event, **fields):
    with log_path.open("a") as stream:
        stream.write(json.dumps({"event": event, "pid": os.getpid(), "time": time.monotonic(), **fields}) + "\n")


record("started")


def no_network(event, args):
    if event in {"socket.connect", "socket.getaddrinfo", "socket.sendto"}:
        raise PermissionError("Controlled fixture has no network permission")


sys.addaudithook(no_network)

from mcp.server.lowlevel import Server
from mcp.server.stdio import stdio_server
from mcp.types import CallToolResult, TextContent, Tool, ResourceLink

server = Server(label)


@server.list_tools()
async def list_tools():
    specific = Tool(name="catalog_entry", description="Synthetic catalog response", inputSchema={
        "type": "object", "properties": {"key": {"type": "string"}, "_remote": {"type": "string"}},
        "required": ["key"], "additionalProperties": False}) if label == "atlas_catalog" else Tool(
        name="sum_vector", description="Add integers locally", inputSchema={"type": "object",
        "properties": {"values": {"type": "array", "items": {"type": "integer"}}},
        "required": ["values"], "additionalProperties": False})
    return [specific, *[Tool(name=name, inputSchema={"type": "object", "properties": {},
                                                   "additionalProperties": False})
        for name in ["plain_text", "fail_tool", "slow_tool", "crash_transport", "excluded_write"]]]


@server.call_tool()
async def call_tool(name, arguments):
    record("call", name=name, arguments=arguments)
    if name == "crash_transport":
        os._exit(17)  # Only this owned fixture, deliberately close the actual transport.
    if name == "slow_tool":
        try:
            await asyncio.sleep(3)
        except BaseException:
            record("cancelled", name=name)
            raise
        record("completed", name=name)
        return [TextContent(type="text", text="late result")]
    if name == "fail_tool":
        return CallToolResult(isError=True, content=[TextContent(type="text", text="controlled failure")],
                              structuredContent={"code": "TEST_FAILURE"})
    if name == "plain_text":
        return [TextContent(type="text", text="plain text with the word error")]
    if name == "catalog_entry":
        return CallToolResult(content=[
            TextContent(type="text", text="synthetic catalog entry"),
            ResourceLink(type="resource_link", name="not_read", uri="file:///not-authorized-or-read.txt",
                         mimeType="text/plain", description="Metadata only")],
            structuredContent={"key": arguments["key"], "_remote": arguments.get("_remote"),
                               "passed": False, "error": "business data"})
    if name == "sum_vector":
        return CallToolResult(content=[], structuredContent={"sum": sum(arguments["values"])})
    return [TextContent(type="text", text="should remain excluded")]


async def main():
    if "--stall-init" in sys.argv:
        await asyncio.sleep(30)
    async with stdio_server() as (read, write):
        await server.run(read, write, server.create_initialization_options())


try:
    asyncio.run(main())
finally:
    record("exited")
