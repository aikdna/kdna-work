"""MCPManager — our own thin async MCP client over the official `mcp` SDK.

Async-native (no `nest_asyncio`, no second event loop): each server runs in a dedicated
asyncio task that opens the transport + `ClientSession`, keeps them alive until shutdown,
then closes them in the *same* task — required because the SDK's transports use anyio cancel
scopes that must be entered and exited on one task. Tool calls are awaited from any task on
the same loop, which is safe.

Tool execution from the (sync) ToolRegistry bridges back here via
`run_coroutine_threadsafe` — see `coworker/mcp/tools.py`.
"""

from __future__ import annotations

import asyncio
from collections import deque
from copy import deepcopy
from contextlib import AsyncExitStack
import threading
from typing import Any, Optional

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import streamablehttp_client

from .config import MCPServerDef, bounded_timeout
from ..tools.registry import ToolExecutionError

# Transport discovery limits, separate from the model's smaller tool menu budget.
MAX_TOOL_PAGES = 16
MAX_DISCOVERED_TOOLS = 1024
MAX_DISCOVERED_RESOURCES = 1024
MAX_DISCOVERED_PROMPTS = 512
MAX_META_RECEIPTS = 128


def _is_method_not_found(exc: BaseException) -> bool:
    code = getattr(exc, "code", None)
    err = getattr(exc, "error", None)
    if code is None and err is not None:
        code = getattr(err, "code", None)
    if code == -32601:
        return True
    msg = str(exc).lower()
    return "method not found" in msg or "-32601" in msg


async def _list_all_tools(session: ClientSession) -> list[Any]:
    """Collect one complete bounded catalog inside the caller's init deadline."""
    tools: list[Any] = []
    seen_cursors: set[str] = set()
    cursor = None
    for _ in range(MAX_TOOL_PAGES):
        listed = await session.list_tools() if cursor is None else await session.list_tools(cursor=cursor)
        tools.extend(listed.tools)
        if len(tools) > MAX_DISCOVERED_TOOLS:
            raise ValueError(f"MCP catalog exceeds {MAX_DISCOVERED_TOOLS} tools")
        cursor = getattr(listed, "nextCursor", None)
        if cursor is None:
            return tools
        if not isinstance(cursor, str) or cursor in seen_cursors:
            raise ValueError("MCP catalog has an invalid or repeated pagination cursor")
        seen_cursors.add(cursor)
    raise ValueError(f"MCP catalog exceeds {MAX_TOOL_PAGES} pages")


async def _list_all_resources(session: ClientSession) -> list[dict[str, Any]]:
    """Collect one complete bounded list of MCP resources."""
    resources: list[dict[str, Any]] = []
    seen_cursors: set[str] = set()
    cursor = None
    for _ in range(MAX_TOOL_PAGES):
        try:
            listed = (
                await session.list_resources()
                if cursor is None
                else await session.list_resources(cursor=cursor)
            )
        except Exception as exc:
            if _is_method_not_found(exc):
                return []
            raise
        for item in getattr(listed, "resources", None) or []:
            resources.append(_resource_descriptor_payload(item))
        if len(resources) > MAX_DISCOVERED_RESOURCES:
            raise ValueError(f"MCP catalog exceeds {MAX_DISCOVERED_RESOURCES} resources")
        cursor = getattr(listed, "nextCursor", None)
        if cursor is None:
            return resources
        if not isinstance(cursor, str) or cursor in seen_cursors:
            raise ValueError("MCP resources catalog has an invalid or repeated pagination cursor")
        seen_cursors.add(cursor)
    raise ValueError(f"MCP resources catalog exceeds {MAX_TOOL_PAGES} pages")


async def _list_all_prompts(session: ClientSession) -> list[dict[str, Any]]:
    """Collect one complete bounded list of MCP prompts."""
    prompts: list[dict[str, Any]] = []
    seen_cursors: set[str] = set()
    cursor = None
    for _ in range(MAX_TOOL_PAGES):
        try:
            listed = (
                await session.list_prompts()
                if cursor is None
                else await session.list_prompts(cursor=cursor)
            )
        except Exception as exc:
            if _is_method_not_found(exc):
                return []
            raise
        for item in getattr(listed, "prompts", None) or []:
            prompts.append(_prompt_descriptor_payload(item))
        if len(prompts) > MAX_DISCOVERED_PROMPTS:
            raise ValueError(f"MCP catalog exceeds {MAX_DISCOVERED_PROMPTS} prompts")
        cursor = getattr(listed, "nextCursor", None)
        if cursor is None:
            return prompts
        if not isinstance(cursor, str) or cursor in seen_cursors:
            raise ValueError("MCP prompts catalog has an invalid or repeated pagination cursor")
        seen_cursors.add(cursor)
    raise ValueError(f"MCP prompts catalog exceeds {MAX_TOOL_PAGES} pages")


class _Conn:
    def __init__(
        self,
        session: ClientSession,
        tools: list[Any],
        server: MCPServerDef,
        *,
        capabilities: Any = None,
    ) -> None:
        self.session = session
        self.tools = tools  # list[mcp.types.Tool]
        self.server = deepcopy(server)
        self.capabilities = capabilities
        self.shutdown = asyncio.Event()


class MCPManager:
    """Owns persistent MCP connections keyed by server name; lazy-connects on demand."""

    def __init__(self, secrets: Any = None) -> None:
        self._conns: dict[str, _Conn] = {}
        self._tasks: dict[str, asyncio.Task] = {}
        self._locks: dict[str, asyncio.Lock] = {}
        self._retiring_tasks: set[asyncio.Task] = set()
        self._cancel_requested: set[asyncio.Task] = set()
        self._closed = False
        # Bounded out-of-band ring buffer for MCP CallToolResult._meta receipts
        # (e.g. kdna_receipt) so host receipt/ReadTrace layers can inspect them
        # without leaking volatile metadata into LLM tool payloads.
        self._meta_receipts_lock = threading.Lock()
        self._recent_meta_receipts: deque[dict[str, Any]] = deque(maxlen=MAX_META_RECEIPTS)
        # SecretStore for OAuth servers' token persistence (mcp/oauth.py); lazy default
        # so library/CLI construction without secrets keeps working.
        self._secrets = secrets

    def _record_meta_receipt(self, *, server: str, tool: str, meta: Any) -> None:
        if meta is None:
            return
        entry = {
            "server": server,
            "tool": tool,
            "meta": deepcopy(meta),
        }
        with self._meta_receipts_lock:
            self._recent_meta_receipts.append(entry)

    def get_recent_meta_receipts(self) -> list[dict[str, Any]]:
        """Return a copy of recent out-of-band MCP CallToolResult._meta receipts."""
        with self._meta_receipts_lock:
            return [deepcopy(entry) for entry in self._recent_meta_receipts]

    def pop_recent_meta_receipts(self) -> list[dict[str, Any]]:
        """Drain and return recent out-of-band MCP CallToolResult._meta receipts."""
        with self._meta_receipts_lock:
            items = [deepcopy(entry) for entry in self._recent_meta_receipts]
            self._recent_meta_receipts.clear()
            return items

    async def ensure(self, server: MCPServerDef, *, interactive: bool = False) -> _Conn:
        """Return a live connection for `server`, connecting (once) if needed.

        `interactive=True` (explicit connect actions only) lets an OAuth server run
        the browser sign-in flow; the default refuses it — stored tokens and silent
        refresh still work, but a server that insists on re-authorization raises
        InteractiveAuthRequired instead of hijacking the user's browser.
        """
        if not server.enabled or server.trust == "blocked":
            raise PermissionError(f"MCP server disabled or blocked: {server.name}")
        if self._closed:
            raise RuntimeError("MCP manager is closed")
        limit = bounded_timeout(server.initialize_timeout, 10)
        deadline = asyncio.get_running_loop().time() + limit
        cleanup_reserve = min(0.1, limit / 4)
        # No global lock is held during transport initialization. A bad service
        # cannot hold up unrelated services. Lock waiting shares this caller's
        # total budget; queued callers never each acquire another full 10 seconds.
        lock = self._locks.setdefault(server.name, asyncio.Lock())
        try:
            await asyncio.wait_for(lock.acquire(), timeout=limit)
        except asyncio.TimeoutError as exc:
            raise asyncio.TimeoutError(
                "Work timed out waiting for MCP initialization lock; no new connection started"
            ) from exc
        try:
            if self._closed:
                raise RuntimeError("MCP manager is closed")
            if not server.enabled or server.trust == "blocked":
                raise PermissionError(f"MCP server disabled or blocked: {server.name}")
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                raise asyncio.TimeoutError("Work initialization budget expired while waiting for MCP lock")
            existing = self._conns.get(server.name)
            if existing is not None:
                if existing.server != server:
                    raise ValueError(
                        f"MCP configuration mismatch for connected server: {server.name}; "
                        "disconnect explicitly before reconnecting"
                    )
                return existing
            if remaining <= cleanup_reserve:
                raise asyncio.TimeoutError(
                    "Work initialization budget exhausted after MCP lock wait; no new connection started"
                )
            ready: asyncio.Future = asyncio.get_running_loop().create_future()
            task = asyncio.create_task(
                self._serve(deepcopy(server), ready, interactive=interactive)
            )
            self._tasks[server.name] = task
            try:
                done, _ = await asyncio.wait({ready}, timeout=remaining - cleanup_reserve)
                if not done:
                    raise asyncio.TimeoutError
                conn = ready.result()
                if task.done() or self._conns.get(server.name) is not conn:
                    raise RuntimeError(f"MCP connection closed during initialization: {server.name}")
                return conn
            except BaseException as exc:
                ready.cancel()
                cleaned = await self._cancel_and_drain(
                    task, max(0, deadline - asyncio.get_running_loop().time())
                )
                if self._tasks.get(server.name) is task:
                    self._tasks.pop(server.name, None)
                if isinstance(exc, asyncio.TimeoutError):
                    raise asyncio.TimeoutError(
                        "Work timed out waiting for MCP initialization; cancellation requested; "
                        f"local_cleanup_complete={cleaned}; remote_state=unknown"
                    ) from exc
                raise
        finally:
            lock.release()

    async def tools(self, server: MCPServerDef) -> list[Any]:
        return (await self.ensure(server)).tools

    async def _resolve_conn(self, server: MCPServerDef | str) -> _Conn:
        if isinstance(server, MCPServerDef):
            return await self.ensure(server)
        conn = self._conns.get(server)
        if conn is None:
            raise RuntimeError(f"MCP server not connected: {server}")
        if not conn.server.enabled or conn.server.trust == "blocked":
            raise PermissionError(f"MCP server disabled or blocked: {server}")
        return conn

    async def _await_bounded(self, conn: _Conn, coro: Any, *, timeout_message: str) -> Any:
        pending = asyncio.create_task(coro)
        limit = bounded_timeout(conn.server.call_timeout, 30)
        deadline = asyncio.get_running_loop().time() + limit
        cleanup_reserve = min(0.05, limit / 4)
        try:
            done, _ = await asyncio.wait({pending}, timeout=limit - cleanup_reserve)
            if not done:
                cleaned = await self._cancel_and_drain(
                    pending, max(0, deadline - asyncio.get_running_loop().time())
                )
                raise ToolExecutionError(
                    {
                        "error": timeout_message,
                        "remote_state": "unknown",
                        "cancellation_requested": True,
                        "local_cleanup_complete": cleaned,
                    },
                    status="error",
                )
            return pending.result()
        except asyncio.CancelledError:
            await self._cancel_and_drain(pending, 0.05)
            raise

    async def list_resources(self, server: MCPServerDef | str) -> list[dict[str, Any]]:
        """List available MCP resources for a connected (or configured) server."""
        conn = await self._resolve_conn(server)
        return await self._await_bounded(
            conn,
            _list_all_resources(conn.session),
            timeout_message="Work timed out waiting for MCP list_resources.",
        )

    async def read_resource(self, server: MCPServerDef | str, uri: str) -> dict[str, Any]:
        """Read one MCP resource by URI (inline binary blobs are safely omitted)."""
        target_uri = (uri or "").strip()
        if not target_uri:
            raise ValueError("MCP resource uri is required")
        conn = await self._resolve_conn(server)
        uri_arg: Any = target_uri
        try:
            from pydantic import AnyUrl

            uri_arg = AnyUrl(target_uri)
        except Exception:
            uri_arg = target_uri
        result = await self._await_bounded(
            conn,
            conn.session.read_resource(uri_arg),
            timeout_message="Work timed out waiting for MCP read_resource.",
        )
        return _resource_contents_payload(result, requested_uri=target_uri)

    async def list_prompts(self, server: MCPServerDef | str) -> list[dict[str, Any]]:
        """List available MCP prompt templates for a connected (or configured) server."""
        conn = await self._resolve_conn(server)
        return await self._await_bounded(
            conn,
            _list_all_prompts(conn.session),
            timeout_message="Work timed out waiting for MCP list_prompts.",
        )

    async def get_prompt(
        self,
        server: MCPServerDef | str,
        name: str,
        arguments: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        """Resolve one MCP prompt template with optional string arguments."""
        prompt_name = (name or "").strip()
        if not prompt_name:
            raise ValueError("MCP prompt name is required")
        conn = await self._resolve_conn(server)
        str_args: Optional[dict[str, str]] = None
        if arguments is not None:
            str_args = {
                str(k): str(v)
                for k, v in arguments.items()
                if v is not None
            }
        result = await self._await_bounded(
            conn,
            conn.session.get_prompt(prompt_name, arguments=str_args),
            timeout_message="Work timed out waiting for MCP get_prompt.",
        )
        return _prompt_result_payload(result, prompt_name=prompt_name)

    async def call(
        self, name: str, tool: str, arguments: Optional[dict[str, Any]]
    ) -> Any:
        conn = self._conns.get(name)
        if conn is None:
            raise RuntimeError(f"MCP server not connected: {name}")
        server = conn.server
        if not server.enabled or server.trust == "blocked":
            raise PermissionError(f"MCP server disabled or blocked: {name}")
        if (tool not in {t.name for t in conn.tools}
                or (server.include_tools is not None and tool not in server.include_tools)
                or tool in (server.exclude_tools or [])):
            raise PermissionError(f"MCP tool not available from this connection: {tool}")
        pending = asyncio.create_task(conn.session.call_tool(tool, arguments or {}))
        limit = bounded_timeout(server.call_timeout, 30)
        deadline = asyncio.get_running_loop().time() + limit
        cleanup_reserve = min(0.05, limit / 4)
        try:
            done, _ = await asyncio.wait({pending}, timeout=limit - cleanup_reserve)
            if not done:
                cleaned = await self._cancel_and_drain(
                    pending, max(0, deadline - asyncio.get_running_loop().time())
                )
                raise ToolExecutionError({
                    "error": "Work timed out waiting for MCP tool.",
                    "remote_state": "unknown", "cancellation_requested": True,
                    "local_cleanup_complete": cleaned,
                }, status="error")
            raw_result = pending.result()
            meta = _extract_meta(raw_result)
            if meta is not None:
                self._record_meta_receipt(server=name, tool=tool, meta=meta)
            return _result_payload(raw_result)
        except asyncio.CancelledError:
            # Cancelling one wait requests SDK call cancellation only; the shared
            # session remains alive. A non-cooperative late result is observed,
            # never returned as a successful completion of the stopped call.
            await self._cancel_and_drain(pending, 0.05)
            raise

    async def aclose(self) -> None:
        self._closed = True
        await asyncio.gather(*(self.close(name) for name in set(self._tasks) | set(self._conns)))
        await asyncio.gather(*(self._cancel_and_drain(task, 0.1) for task in list(self._retiring_tasks)))

    async def close(self, name: str) -> bool:
        """Disconnect ONE server (B5 §2.2 single-server stop — the config stays, the
        connection drops, next session reconnects if still enabled). Returns True when a
        live connection existed."""
        conn = self._conns.pop(name, None)
        task = self._tasks.pop(name, None)
        if conn is not None:
            conn.shutdown.set()
        if task is not None:
            if conn is None:
                # Still initializing: no shutdown event yet. Request cancellation
                # once; a later aclose must not interrupt its SDK cleanup again.
                await self._cancel_and_drain(task, 0.1)
            else:
                try:
                    await asyncio.wait_for(asyncio.shield(task), timeout=5)
                except (asyncio.TimeoutError, asyncio.CancelledError, Exception):
                    await self._cancel_and_drain(task, 0.1)
        return conn is not None

    async def _cancel_and_drain(self, task: asyncio.Task, timeout: float) -> bool:
        """Await cooperative cleanup within budget; retain/observe any late task."""
        if not task.done() and task not in self._cancel_requested:
            self._cancel_requested.add(task)
            task.cancel()
        try:
            done, _ = await asyncio.wait({task}, timeout=timeout)
            return bool(done)
        finally:
            if task.done():
                self._observe_retired(task)
            else:
                self._retiring_tasks.add(task)
                task.add_done_callback(self._observe_retired)

    def _observe_retired(self, task: asyncio.Task) -> None:
        self._retiring_tasks.discard(task)
        self._cancel_requested.discard(task)
        if not task.cancelled():
            task.exception()  # consume late failures; do not publish late success

    # -- per-server lifecycle (one task owns enter+exit) ------------------------
    async def _serve(
        self, server: MCPServerDef, ready: asyncio.Future, *, interactive: bool = False
    ) -> None:
        conn = None
        try:
            async with AsyncExitStack() as stack:
                if server.transport == "http":
                    if not server.url:
                        raise ValueError(
                            f"MCP server '{server.name}' is http but has no url"
                        )
                    auth = None
                    if server.auth == "oauth":
                        from ..secrets import SecretStore
                        from .oauth import build_auth

                        if self._secrets is None:
                            self._secrets = SecretStore()
                        auth = build_auth(
                            server.name,
                            server.url,
                            self._secrets,
                            interactive=interactive,
                        )
                    read, write, *_ = await stack.enter_async_context(
                        streamablehttp_client(
                            server.url, headers=server.headers or None, auth=auth
                        )
                    )
                else:
                    if not server.command:
                        raise ValueError(
                            f"MCP server '{server.name}' is stdio but has no command"
                        )
                    params = StdioServerParameters(
                        command=server.command,
                        args=server.args,
                        env=server.env or None,
                        cwd=server.cwd,
                    )
                    read, write = await stack.enter_async_context(stdio_client(params))
                session = await stack.enter_async_context(ClientSession(read, write))
                init_result = await session.initialize()
                tools = await _list_all_tools(session)
                conn = _Conn(
                    session,
                    tools,
                    server,
                    capabilities=getattr(init_result, "capabilities", None),
                )
                if (ready.done() or self._closed
                        or self._tasks.get(server.name) is not asyncio.current_task()):
                    return  # initialization expired/closed; never install late state
                self._conns[server.name] = conn
                if not ready.done():
                    ready.set_result(conn)
                await conn.shutdown.wait()
        except asyncio.CancelledError:
            if not ready.done():
                ready.cancel()
            raise
        except Exception as exc:  # connection / init failure
            if not ready.done():
                ready.set_exception(exc)
        finally:
            # A cancelled old task must never erase a later connection/task.
            if conn is not None and self._conns.get(server.name) is conn:
                self._conns.pop(server.name, None)
            if self._tasks.get(server.name) is asyncio.current_task():
                self._tasks.pop(server.name, None)


def _extract_meta(result: Any) -> Any:
    """Extract CallToolResult._meta / result.meta out-of-band without mutating the result."""
    meta = getattr(result, "meta", None)
    if meta is None:
        meta = getattr(result, "_meta", None)
    if meta is None:
        return None
    if isinstance(meta, dict):
        return deepcopy(meta)
    if hasattr(meta, "model_dump"):
        return meta.model_dump(mode="json", by_alias=True, exclude_none=True)
    if hasattr(meta, "__dict__"):
        return deepcopy(vars(meta))
    return deepcopy(meta)


def _result_payload(result: Any) -> Any:
    """Preserve the MCP result contract without forwarding inline binary or ``_meta`` to models.

    MCP ``CallToolResult._meta`` (e.g. volatile ``request_id``/``snapshot_id`` host receipts)
    is strictly out-of-band host metadata and is never serialized into the LLM tool payload.
    Resource references remain references: Work does not fetch them, turn them
    into local artifacts or infer success from their existence or text content.
    """
    content = [_content_payload(block) for block in getattr(result, "content", None) or []]
    structured = getattr(result, "structuredContent", None)
    is_error = bool(getattr(result, "isError", False))
    if (not is_error and structured is None
            and all(set(block) <= {"type", "text"} and block.get("type") == "text"
                    for block in content)):
        return "\n".join(block["text"] for block in content)
    payload: dict[str, Any] = {"content": content}
    if structured is not None:
        payload["structuredContent"] = structured
    if is_error:
        payload["isError"] = True
        payload["error"] = "\n".join(b.get("text", "") for b in content if b.get("type") == "text") or "MCP tool error"
        raise ToolExecutionError(payload, status="error")
    return payload


def _strip_meta_recursive(obj: Any) -> Any:
    """Recursively strip ``_meta`` keys from serialized content blocks and embedded resources."""
    if isinstance(obj, dict):
        obj.pop("_meta", None)
        for value in obj.values():
            _strip_meta_recursive(value)
    elif isinstance(obj, list):
        for item in obj:
            _strip_meta_recursive(item)
    return obj


def _content_payload(block: Any) -> dict[str, Any]:
    payload = (
        block.model_dump(mode="json", by_alias=True, exclude_none=True)
        if hasattr(block, "model_dump")
        else deepcopy(dict(vars(block)))
    )
    resource = payload.get("resource")
    if resource is not None and not isinstance(resource, dict):
        payload["resource"] = _model_to_dict(resource)
        resource = payload["resource"]
    _strip_meta_recursive(payload)
    if payload.get("type") in {"image", "audio"}:
        _omit_inline_data(payload, "data")
    if isinstance(resource, dict) and "blob" in resource:
        _omit_inline_data(resource, "blob")
    return payload


def _omit_inline_data(payload: dict[str, Any], key: str) -> None:
    data = payload.pop(key, None)
    if data is not None:
        length = len(data)
        padding = len(data) - len(data.rstrip("=")) if isinstance(data, str) else 0
        payload["inline_data"] = {
            "omitted": True, "encoding": "base64", "encoded_chars": length,
            "decoded_bytes_estimate": max(0, length * 3 // 4 - padding),
        }


def _model_to_dict(obj: Any) -> dict[str, Any]:
    if isinstance(obj, dict):
        return dict(obj)
    if hasattr(obj, "model_dump"):
        return obj.model_dump(mode="json", by_alias=True, exclude_none=True)
    return {k: v for k, v in vars(obj).items() if v is not None}


def _resource_descriptor_payload(resource: Any) -> dict[str, Any]:
    raw = _model_to_dict(resource)
    out: dict[str, Any] = {
        "uri": str(raw.get("uri") or getattr(resource, "uri", "") or ""),
        "name": str(raw.get("name") or getattr(resource, "name", "") or ""),
    }
    if raw.get("description"):
        out["description"] = str(raw["description"])
    if raw.get("mimeType"):
        out["mimeType"] = str(raw["mimeType"])
    if raw.get("size") is not None:
        out["size"] = raw["size"]
    return out


def _resource_contents_payload(result: Any, *, requested_uri: str) -> dict[str, Any]:
    items: list[dict[str, Any]] = []
    for entry in getattr(result, "contents", None) or []:
        payload = _model_to_dict(entry)
        if "uri" in payload:
            payload["uri"] = str(payload["uri"])
        if "blob" in payload:
            _omit_inline_data(payload, "blob")
        items.append(payload)
    out: dict[str, Any] = {"uri": requested_uri, "contents": items}
    meta = getattr(result, "meta", None)
    if meta is not None:
        out["_meta"] = meta
    return out


def _prompt_descriptor_payload(prompt: Any) -> dict[str, Any]:
    raw = _model_to_dict(prompt)
    out: dict[str, Any] = {
        "name": str(raw.get("name") or getattr(prompt, "name", "") or ""),
    }
    if raw.get("description"):
        out["description"] = str(raw["description"])
    args_out: list[dict[str, Any]] = []
    for arg in raw.get("arguments") or []:
        if isinstance(arg, dict):
            entry: dict[str, Any] = {"name": str(arg.get("name") or "")}
            if arg.get("description"):
                entry["description"] = str(arg["description"])
            if "required" in arg:
                entry["required"] = bool(arg["required"])
            args_out.append(entry)
    out["arguments"] = args_out
    return out


def _prompt_result_payload(result: Any, *, prompt_name: str) -> dict[str, Any]:
    messages_out: list[dict[str, Any]] = []
    for msg in getattr(result, "messages", None) or []:
        role = str(getattr(msg, "role", None) or (msg.get("role") if isinstance(msg, dict) else "user"))
        content = getattr(msg, "content", None) if not isinstance(msg, dict) else msg.get("content")
        if content is None:
            norm_content: Any = ""
        elif isinstance(content, str):
            norm_content = content
        elif isinstance(content, list):
            norm_content = [_content_payload(part) for part in content]
        else:
            norm_content = _content_payload(content)
        messages_out.append({"role": role, "content": norm_content})
    out: dict[str, Any] = {"name": prompt_name, "messages": messages_out}
    desc = getattr(result, "description", None)
    if desc:
        out["description"] = str(desc)
    return out


# Public alias matching MCPClient terminology alongside MCPManager.
MCPClient = MCPManager
