"""Tests for full MCP primitives (list_resources, read_resource, list_prompts, get_prompt)
across stdio and streamable-http transports and safe read-only tool wrappers."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest
from mcp.types import (
    BlobResourceContents,
    GetPromptResult,
    ListPromptsResult,
    ListResourcesResult,
    Prompt,
    PromptArgument,
    PromptMessage,
    ReadResourceResult,
    Resource,
    TextContent,
    TextResourceContents,
    Tool,
)

import coworker.mcp.client as client_module
from coworker.mcp import MCPClient, MCPManager, MCPServerDef, build_callables, build_primitive_callables
from coworker.risk import RiskClass, classify
from coworker.tools.registry import ToolExecutionError, ToolRegistry, current_tool_cancellation


class _FakeSession:
    def __init__(
        self,
        *,
        resources=None,
        resource_blobs=None,
        prompts=None,
        prompt_results=None,
        fail_method_not_found: bool = False,
        hang_read: bool = False,
    ):
        self._resources = resources or []
        self._resource_blobs = resource_blobs or {}
        self._prompts = prompts or []
        self._prompt_results = prompt_results or {}
        self._fail_method_not_found = fail_method_not_found
        self._hang_read = hang_read
        self.read_uris: list[str] = []
        self.prompt_calls: list[tuple[str, dict[str, str] | None]] = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def initialize(self):
        return SimpleNamespace(
            capabilities=SimpleNamespace(
                resources=SimpleNamespace(subscribe=False) if self._resources else None,
                prompts=SimpleNamespace(listChanged=False) if self._prompts else None,
            )
        )

    async def list_tools(self, cursor=None):
        return SimpleNamespace(
            tools=[Tool(name="ping", inputSchema={"type": "object", "properties": {}})],
            nextCursor=None,
        )

    async def list_resources(self, cursor=None):
        if self._fail_method_not_found:
            raise RuntimeError("Method not found (-32601)")
        if cursor is None and len(self._resources) > 1:
            return ListResourcesResult(resources=[self._resources[0]], nextCursor="page-2")
        if cursor == "page-2":
            return ListResourcesResult(resources=self._resources[1:], nextCursor=None)
        return ListResourcesResult(resources=self._resources, nextCursor=None)

    async def read_resource(self, uri):
        if self._hang_read:
            await asyncio.sleep(5)
        uri_str = str(uri)
        self.read_uris.append(uri_str)
        return self._resource_blobs[uri_str]

    async def list_prompts(self, cursor=None):
        if self._fail_method_not_found:
            raise RuntimeError("Method not found (-32601)")
        if cursor is None and len(self._prompts) > 1:
            return ListPromptsResult(prompts=[self._prompts[0]], nextCursor="p2")
        if cursor == "p2":
            return ListPromptsResult(prompts=self._prompts[1:], nextCursor=None)
        return ListPromptsResult(prompts=self._prompts, nextCursor=None)

    async def get_prompt(self, name, arguments=None):
        self.prompt_calls.append((name, arguments))
        return self._prompt_results[name]


@pytest.mark.parametrize("transport", ["stdio", "http"])
async def test_mcp_client_resources_and_prompts_over_stdio_and_streamable_http(
    monkeypatch, transport: str
):
    assert MCPClient is MCPManager
    resources = [
        Resource(
            uri="memo://notes/1",
            name="Roadmap",
            description="Q3 roadmap",
            mimeType="text/markdown",
        ),
        Resource(
            uri="memo://binary/logo.png",
            name="Logo",
            mimeType="image/png",
        ),
    ]
    resource_blobs = {
        "memo://notes/1": ReadResourceResult(
            contents=[
                TextResourceContents(
                    uri="memo://notes/1",
                    mimeType="text/markdown",
                    text="# Roadmap\nShip MCP primitives.",
                )
            ]
        ),
        "memo://binary/logo.png": ReadResourceResult(
            contents=[
                BlobResourceContents(
                    uri="memo://binary/logo.png",
                    mimeType="image/png",
                    blob="iVBORw0KGgo=",
                )
            ]
        ),
    }
    prompts = [
        Prompt(
            name="summarize",
            description="Summarize a topic",
            arguments=[PromptArgument(name="topic", description="Topic name", required=True)],
        ),
        Prompt(name="checklist", description="Release checklist"),
    ]
    prompt_results = {
        "summarize": GetPromptResult(
            description="Summary prompt",
            messages=[
                PromptMessage(
                    role="user",
                    content=TextContent(type="text", text="Summarize KDNA Work."),
                )
            ],
        )
    }
    session = _FakeSession(
        resources=resources,
        resource_blobs=resource_blobs,
        prompts=prompts,
        prompt_results=prompt_results,
    )
    transports_opened: list[str] = []

    @asynccontextmanager
    async def fake_stdio(params):
        transports_opened.append("stdio")
        yield (object(), object())

    @asynccontextmanager
    async def fake_http(url, headers=None, auth=None):
        transports_opened.append("http")
        yield (object(), object(), lambda: None)

    monkeypatch.setattr(client_module, "stdio_client", fake_stdio)
    monkeypatch.setattr(client_module, "streamablehttp_client", fake_http)
    monkeypatch.setattr(client_module, "ClientSession", lambda r, w: session)

    server = (
        MCPServerDef("docs", "stdio", command="fake-mcp")
        if transport == "stdio"
        else MCPServerDef("docs", "http", url="https://mcp.example.test/mcp")
    )
    client = MCPClient()
    try:
        listed_res = await client.list_resources(server)
        assert transports_opened == [transport]
        assert [r["uri"] for r in listed_res] == ["memo://notes/1", "memo://binary/logo.png"]
        assert listed_res[0]["name"] == "Roadmap"

        read_text = await client.read_resource("docs", "memo://notes/1")
        assert read_text["uri"] == "memo://notes/1"
        assert read_text["contents"][0]["text"] == "# Roadmap\nShip MCP primitives."

        # Inline binary blobs are omitted safely with byte estimate metadata.
        read_blob = await client.read_resource("docs", "memo://binary/logo.png")
        assert "blob" not in read_blob["contents"][0]
        assert read_blob["contents"][0]["inline_data"]["omitted"] is True

        listed_prompts = await client.list_prompts("docs")
        assert [p["name"] for p in listed_prompts] == ["summarize", "checklist"]
        assert listed_prompts[0]["arguments"] == [
            {"name": "topic", "description": "Topic name", "required": True}
        ]

        fetched = await client.get_prompt("docs", "summarize", {"topic": "KDNA", "limit": 5})
        assert session.prompt_calls == [("summarize", {"topic": "KDNA", "limit": "5"})]
        assert fetched["name"] == "summarize"
        assert fetched["description"] == "Summary prompt"
        assert fetched["messages"][0]["role"] == "user"
        assert fetched["messages"][0]["content"]["text"] == "Summarize KDNA Work."
    finally:
        await client.aclose()


async def test_mcp_client_handles_method_not_found_and_timeout_and_blocked(monkeypatch):
    session = _FakeSession(fail_method_not_found=True, hang_read=True)

    @asynccontextmanager
    async def fake_stdio(params):
        yield (object(), object())

    monkeypatch.setattr(client_module, "stdio_client", fake_stdio)
    monkeypatch.setattr(client_module, "ClientSession", lambda r, w: session)

    server = MCPServerDef("minimal", "stdio", command="fake-mcp", call_timeout=0.05)
    client = MCPClient()
    try:
        assert await client.list_resources(server) == []
        assert await client.list_prompts(server) == []
        with pytest.raises(ToolExecutionError):
            await client.read_resource("minimal", "memo://slow")
    finally:
        await client.aclose()

    blocked = MCPServerDef("blocked", "stdio", command="x", trust="blocked")
    with pytest.raises(PermissionError):
        await client.list_resources(blocked)


async def test_read_only_primitive_tools_register_alongside_server_tools():
    loop = asyncio.get_running_loop()
    server = MCPServerDef("kb", "stdio", command="fake", requires_approval=True)
    remote_tools = [
        Tool(name="list_resources", inputSchema={"type": "object", "properties": {}}),
        Tool(name="search_docs", inputSchema={"type": "object", "properties": {}}),
    ]

    async def call_tool(name, args):
        return f"tool:{name}"

    async def list_resources():
        return [{"uri": "kb://guide", "name": "Guide"}]

    async def read_resource(uri):
        return {"uri": uri, "contents": [{"text": "Guide content"}]}

    async def list_prompts():
        return [{"name": "review", "arguments": []}]

    async def get_prompt(name, arguments):
        return {"name": name, "messages": [{"role": "user", "content": f"Review {arguments}"}]}

    fns = build_callables(
        server,
        remote_tools,
        call_tool,
        loop,
        list_resources_async=list_resources,
        read_resource_async=read_resource,
        list_prompts_async=list_prompts,
        get_prompt_async=get_prompt,
    )
    registry = ToolRegistry()
    registry.register_all(fns)

    names = set(registry.names())
    # Collision avoidance: remote `list_resources` keeps `mcp__kb__list_resources`,
    # while primitive falls back cleanly to `mcp__kb__mcp_list_resources`.
    assert "mcp__kb__list_resources" in names
    assert "mcp__kb__mcp_list_resources" in names
    assert "mcp__kb__read_resource" in names
    assert "mcp__kb__list_prompts" in names
    assert "mcp__kb__get_prompt" in names

    # All 4 primitive tools are strictly safe read-only (RiskClass.READ, requires_approval=False).
    for prim_name in (
        "mcp__kb__mcp_list_resources",
        "mcp__kb__read_resource",
        "mcp__kb__list_prompts",
        "mcp__kb__get_prompt",
    ):
        spec = registry.get(prim_name)
        assert spec.metadata.requires_approval is False
        assert classify(prim_name, spec.metadata, arguments={}) is RiskClass.READ

    assert await asyncio.to_thread(registry.execute, "mcp__kb__mcp_list_resources", {}) == [
        {"uri": "kb://guide", "name": "Guide"}
    ]
    assert await asyncio.to_thread(
        registry.execute, "mcp__kb__read_resource", {"uri": "kb://guide"}
    ) == {"uri": "kb://guide", "contents": [{"text": "Guide content"}]}
    assert await asyncio.to_thread(registry.execute, "mcp__kb__list_prompts", {}) == [
        {"name": "review", "arguments": []}
    ]
    assert await asyncio.to_thread(
        registry.execute, "mcp__kb__get_prompt", {"name": "review", "arguments": {"x": "1"}}
    ) == {"name": "review", "messages": [{"role": "user", "content": "Review {'x': '1'}"}]}

    # Standalone build_primitive_callables also respects cancellation cleanly.
    prim_only = build_primitive_callables(
        server, loop, list_resources_async=list_resources
    )
    token = current_tool_cancellation.set(lambda: True)
    try:
        with pytest.raises(ToolExecutionError) as exc_info:
            prim_only[0]()
        assert exc_info.value.status == "interrupted"
    finally:
        current_tool_cancellation.reset(token)
