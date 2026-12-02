"""Turn MCP tools into ToolRegistry-ready callables.

Each MCP tool becomes a sync callable (so it fits the registry's `execute` contract, which
the engine already runs via `asyncio.to_thread`). The callable bridges back to the live
async session on the server loop via `run_coroutine_threadsafe`. We attach `ToolMetadata`
(category="mcp", `requires_approval` per config) so the PermissionEngine gates it, and an
explicit OpenAI schema built straight from the MCP `inputSchema` for fidelity.
"""

from __future__ import annotations

import asyncio
from concurrent.futures import TimeoutError as FutureTimeoutError
import hashlib
import json
import re
import time
from typing import Any, Awaitable, Callable

import aisuite as ai

from .config import MCPServerDef, TOOL_EFFECTS, bounded_timeout
from ..tools.registry import ToolExecutionError, current_tool_cancellation

CallAsync = Callable[[str, dict[str, Any]], Awaitable[Any]]

_PLAIN_COMPONENT = re.compile(r"[a-zA-Z0-9-]+(?:_[a-zA-Z0-9-]+)*\Z")
_MAX_NAME = 64  # OpenAI function-name limit


def tool_name(server: str, tool: str) -> str:
    """Stable display identifier; source identity lives in metadata, never parsing.

    Preserve unambiguous ordinary names. Everything else uses a disjoint digest
    namespace, so cleaning, separator ambiguity and truncation cannot alias a
    preserved ordinary name. The registry also rejects duplicate identifiers.
    """
    base = f"mcp__{server}__{tool}"
    if (_PLAIN_COMPONENT.fullmatch(server) and _PLAIN_COMPONENT.fullmatch(tool)
            and len(base) <= _MAX_NAME):
        return base
    identity = json.dumps([server, tool], ensure_ascii=False, separators=(",", ":"))
    return "mcp_h_" + hashlib.sha256(identity.encode("utf-8")).hexdigest()[:58]


def _openai_schema(name: str, mcp_tool: Any) -> dict[str, Any]:
    params = getattr(mcp_tool, "inputSchema", None) or {
        "type": "object",
        "properties": {},
    }
    description = (getattr(mcp_tool, "description", None) or "")[:1024]
    return {
        "type": "function",
        "function": {"name": name, "description": description, "parameters": params},
    }


def _filtered(mcp_tools: list[Any], server: MCPServerDef) -> list[Any]:
    out = mcp_tools
    if server.include_tools is not None:
        allow = set(server.include_tools)
        out = [t for t in out if t.name in allow]
    if server.exclude_tools:
        block = set(server.exclude_tools)
        out = [t for t in out if t.name not in block]
    return out


def build_callables(
    server: MCPServerDef,
    mcp_tools: list[Any],
    call_async: CallAsync,
    loop: asyncio.AbstractEventLoop,
    *,
    timeout: float = 30.0,
) -> list[Callable[..., Any]]:
    """Wrap a server's (filtered) MCP tools as registry-ready callables."""
    callables: list[Callable[..., Any]] = []
    wait_limit = min(bounded_timeout(timeout, 30), bounded_timeout(server.call_timeout, 30))

    def bind(remote: str) -> Callable[..., Any]:
        # remote is a closure value: a business argument named _remote remains an
        # ordinary argument and cannot change the registered target.
        def invoke(**kwargs: Any) -> Any:
            stopped = current_tool_cancellation.get()
            if stopped is not None and stopped():
                raise ToolExecutionError({
                    "error": "Work stopped waiting before MCP dispatch.",
                    "remote_state": "not_started", "cancellation_requested": False,
                }, status="interrupted")
            future = asyncio.run_coroutine_threadsafe(call_async(remote, kwargs), loop)
            deadline = time.monotonic() + wait_limit

            def check_boundary() -> float:
                interrupted = stopped is not None and stopped()
                remaining = deadline - time.monotonic()
                if interrupted or remaining <= 0:
                    future.cancel()
                    raise ToolExecutionError({
                        "error": ("Work stopped waiting for MCP tool." if interrupted
                                  else "Work timed out waiting for MCP tool."),
                        "remote_state": "unknown", "cancellation_requested": True,
                    }, status="interrupted" if interrupted else "error")
                return remaining

            def receive(timeout: float | None = None) -> Any:
                try:
                    value = future.result(timeout=timeout)
                except BaseException:
                    check_boundary()
                    raise
                # This post-receipt check is the wrapper's acceptance point.
                # Stop/deadline observed here wins over the received value; a
                # later Stop does not retroactively rewrite an accepted result.
                check_boundary()
                return value

            while True:
                remaining = check_boundary()
                try:
                    return receive(timeout=min(0.05, remaining))
                except FutureTimeoutError:
                    # A remote coroutine can itself raise TimeoutError. Do not
                    # misinterpret a completed failure as another polling tick.
                    if future.done():
                        return receive()
        return invoke

    for mcp_tool in _filtered(mcp_tools, server):
        name = tool_name(server.name, mcp_tool.name)
        remote = mcp_tool.name
        effect = server.tool_effects.get(remote)

        _invoke = bind(remote)

        # We attach the schema + metadata explicitly (rather than via `ai.tool`, which would
        # try to derive a schema from this `**kwargs` wrapper): the registry reads both attrs.
        _invoke.__name__ = name
        _invoke.__doc__ = (
            getattr(mcp_tool, "description", None)
            or f"MCP tool {remote} from {server.name}"
        )
        _invoke.__aisuite_tool_metadata__ = ai.ToolMetadata(
            name=name,
            category="mcp",
            risk_level="medium",
            capabilities=[server.name],
            requires_approval=server.requires_approval,
            metadata={
                "mcp_source": {"server": server.name, "tool": remote},
                "effect": effect if isinstance(effect, str) and effect in TOOL_EFFECTS else "external",
            },
        )
        _invoke.__coworker_schema__ = _openai_schema(name, mcp_tool)
        callables.append(_invoke)
    return callables
