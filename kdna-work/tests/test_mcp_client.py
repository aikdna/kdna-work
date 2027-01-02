"""Unit tests for MCPManager / MCPClient CallToolResult._meta stripping and out-of-band capture (A1')."""

from __future__ import annotations

import json
from types import SimpleNamespace
import threading

import pytest
from mcp.types import (
    BlobResourceContents,
    CallToolResult,
    EmbeddedResource,
    ResourceLink,
    TextContent,
    TextResourceContents,
    Tool,
)

from coworker.mcp.client import (
    MAX_META_RECEIPTS,
    MCPClient,
    MCPManager,
    _Conn,
    _result_payload,
)
from coworker.mcp.config import MCPServerDef
from coworker.tools.registry import ToolExecutionError


def _tool(name: str = "kdna.read") -> Tool:
    return Tool(name=name, inputSchema={"type": "object", "properties": {}})


def test_result_payload_strips_meta_and_returns_raw_plain_text():
    """A text-only MCP result with non-empty _meta must return the raw plain text
    string with ZERO _meta / volatile request_id leaked or double-JSON wrapped."""
    result = CallToolResult(
        content=[TextContent(type="text", text="Catalog body line 1")],
        _meta={
            "kdna_receipt": {
                "request_id": "mcp:123",
                "snapshot_id": "snap:volatile-999",
            }
        },
    )
    payload = _result_payload(result)
    assert payload == "Catalog body line 1"
    assert isinstance(payload, str)
    assert "_meta" not in payload
    assert "mcp:123" not in payload
    assert "snap:volatile-999" not in payload

    # Plain SimpleNamespace fakes using `.meta` behave identically.
    ns_result = SimpleNamespace(
        content=[SimpleNamespace(type="text", text="Plain text payload")],
        structuredContent=None,
        meta={"kdna_receipt": {"request_id": "mcp:ns-456"}},
        isError=False,
    )
    ns_payload = _result_payload(ns_result)
    assert ns_payload == "Plain text payload"
    assert "mcp:ns-456" not in ns_payload


def test_result_payload_excludes_meta_from_structured_mixed_and_error_results():
    """Structured, mixed-content, and isError MCP results must never include _meta."""
    structured = _result_payload(
        CallToolResult(
            content=[TextContent(type="text", text="ok")],
            structuredContent={"items": ["j:1"]},
            _meta={"kdna_receipt": {"request_id": "mcp:struct-1"}},
        )
    )
    assert isinstance(structured, dict)
    assert structured["structuredContent"] == {"items": ["j:1"]}
    assert "_meta" not in structured
    assert "mcp:struct-1" not in json.dumps(structured)

    mixed = _result_payload(
        CallToolResult(
            content=[
                TextContent(type="text", text="Attached"),
                ResourceLink(
                    type="resource_link",
                    name="spec",
                    uri="file:///example/spec.txt",
                    mimeType="text/plain",
                ),
            ],
            _meta={"kdna_receipt": {"request_id": "mcp:mixed-2"}},
        )
    )
    assert isinstance(mixed, dict)
    assert "_meta" not in mixed
    assert "mcp:mixed-2" not in json.dumps(mixed)

    with pytest.raises(ToolExecutionError) as caught:
        _result_payload(
            CallToolResult(
                isError=True,
                content=[TextContent(type="text", text="denied")],
                structuredContent={"code": "READ_DENIED"},
                _meta={"kdna_receipt": {"request_id": "mcp:err-3"}},
            )
        )
    assert caught.value.status == "error"
    assert caught.value.payload["isError"] is True
    assert caught.value.payload["structuredContent"] == {"code": "READ_DENIED"}
    assert "_meta" not in caught.value.payload
    assert "mcp:err-3" not in json.dumps(caught.value.payload)


async def test_manager_call_captures_meta_receipt_out_of_band_without_leaking_to_model():
    """MCPManager.call records CallToolResult._meta out-of-band on the manager while
    delivering clean plain-text or error payloads to the model."""
    assert MCPClient is MCPManager
    responses = [
        CallToolResult(
            content=[TextContent(type="text", text="Deterministic body")],
            _meta={"kdna_receipt": {"request_id": "mcp:123", "asset_id": "asset:demo"}},
        ),
        CallToolResult(
            isError=True,
            content=[TextContent(type="text", text="budget exceeded")],
            _meta={"kdna_receipt": {"request_id": "mcp:err-456", "status": "rejected"}},
        ),
        CallToolResult(
            content=[TextContent(type="text", text="No meta call")],
        ),
    ]

    async def fake_call_tool(tool_name, arguments):
        return responses.pop(0)

    manager = MCPManager()
    manager._conns["kdna"] = _Conn(
        SimpleNamespace(call_tool=fake_call_tool),
        [_tool("kdna.read")],
        MCPServerDef("kdna", "stdio"),
    )
    try:
        model_payload = await manager.call("kdna", "kdna.read", {"judgment_ids": ["j:1"]})
        assert model_payload == "Deterministic body"
        assert "mcp:123" not in model_payload
        assert "_meta" not in model_payload

        with pytest.raises(ToolExecutionError) as caught:
            await manager.call("kdna", "kdna.read", {"judgment_ids": ["j:2"]})
        assert "_meta" not in caught.value.payload
        assert "mcp:err-456" not in json.dumps(caught.value.payload)

        plain_payload = await manager.call("kdna", "kdna.read", {"judgment_ids": ["j:3"]})
        assert plain_payload == "No meta call"

        # Non-destructive inspection returns both captured receipts in order.
        peeked = manager.get_recent_meta_receipts()
        assert len(peeked) == 2
        assert peeked[0] == {
            "server": "kdna",
            "tool": "kdna.read",
            "meta": {"kdna_receipt": {"request_id": "mcp:123", "asset_id": "asset:demo"}},
        }
        assert peeked[1] == {
            "server": "kdna",
            "tool": "kdna.read",
            "meta": {"kdna_receipt": {"request_id": "mcp:err-456", "status": "rejected"}},
        }

        # Mutating the returned copy does not corrupt internal manager state.
        peeked[0]["meta"]["kdna_receipt"]["request_id"] = "tampered"
        popped = manager.pop_recent_meta_receipts()
        assert popped[0]["meta"]["kdna_receipt"]["request_id"] == "mcp:123"
        assert len(popped) == 2
        assert manager.get_recent_meta_receipts() == []
    finally:
        await manager.aclose()


async def test_manager_meta_receipt_ring_buffer_is_bounded():
    """The out-of-band receipt buffer stays bounded at MAX_META_RECEIPTS."""
    counter = 0

    async def fake_call_tool(tool_name, arguments):
        nonlocal counter
        counter += 1
        return CallToolResult(
            content=[TextContent(type="text", text="ok")],
            _meta={"kdna_receipt": {"request_id": f"mcp:{counter}"}},
        )

    manager = MCPManager()
    manager._conns["kdna"] = _Conn(
        SimpleNamespace(call_tool=fake_call_tool),
        [_tool("kdna.read")],
        MCPServerDef("kdna", "stdio"),
    )
    try:
        total = MAX_META_RECEIPTS + 5
        for _ in range(total):
            out = await manager.call("kdna", "kdna.read", {})
            assert out == "ok"
        receipts = manager.get_recent_meta_receipts()
        assert len(receipts) == MAX_META_RECEIPTS
        assert receipts[0]["meta"]["kdna_receipt"]["request_id"] == "mcp:6"
        assert receipts[-1]["meta"]["kdna_receipt"]["request_id"] == f"mcp:{total}"
    finally:
        await manager.aclose()


def test_embedded_resource_strips_nested_meta_from_model_payload():
    """P1-13: EmbeddedResource blocks (pydantic and SimpleNamespace) must strip _meta
    from both the outer block and nested resource object while keeping URI/content."""
    result = CallToolResult(
        content=[
            EmbeddedResource(
                type="resource",
                resource=TextResourceContents(
                    uri="file:///example/doc.txt",
                    mimeType="text/plain",
                    text="Clean resource body",
                    _meta={"kdna_receipt": {"request_id": "mcp:nested-text-1"}},
                ),
                _meta={"block_trace": "outer-secret"},
            ),
            EmbeddedResource(
                type="resource",
                resource=BlobResourceContents(
                    uri="blob:example/bin",
                    mimeType="application/octet-stream",
                    blob="YQ==",
                    _meta={"kdna_receipt": {"request_id": "mcp:nested-blob-2"}},
                ),
            ),
        ],
        _meta={"kdna_receipt": {"request_id": "mcp:top-0"}},
    )
    payload = _result_payload(result)
    serialized = json.dumps(payload)
    assert "_meta" not in serialized
    assert "mcp:nested-text-1" not in serialized
    assert "outer-secret" not in serialized
    assert "mcp:nested-blob-2" not in serialized
    assert "mcp:top-0" not in serialized
    assert payload["content"][0]["resource"]["text"] == "Clean resource body"
    assert payload["content"][0]["resource"]["uri"] == "file:///example/doc.txt"
    assert "blob" not in payload["content"][1]["resource"]
    assert payload["content"][1]["resource"]["inline_data"]["omitted"] is True

    # SimpleNamespace fallback with nested resource object also strips _meta cleanly.
    ns_block = SimpleNamespace(
        type="resource",
        _meta={"outer": "drop"},
        resource=SimpleNamespace(uri="file:///example/ns.txt", text="hello", _meta={"inner": "drop"}),
    )
    ns_payload = _result_payload(SimpleNamespace(content=[ns_block], structuredContent=None, isError=False))
    assert "_meta" not in json.dumps(ns_payload)
    assert ns_payload["content"][0]["resource"]["text"] == "hello"


def test_meta_receipt_ring_buffer_thread_safe_concurrent_record_and_pop():
    """P1-13: Concurrent recording, peeking, and atomic pop across threads never lose
    or duplicate receipts or raise deque mutation errors."""
    manager = MCPManager()
    total_writers = 4
    per_writer = 25  # 100 total <= MAX_META_RECEIPTS (128)
    expected_ids = {f"w{w}-{i}" for w in range(total_writers) for i in range(per_writer)}
    collected: list[str] = []
    collected_lock = threading.Lock()
    errors: list[BaseException] = []
    stop_readers = threading.Event()

    def writer(wid: int) -> None:
        try:
            for i in range(per_writer):
                manager._record_meta_receipt(
                    server="kdna",
                    tool="kdna.read",
                    meta={"kdna_receipt": {"request_id": f"w{wid}-{i}"}},
                )
        except BaseException as exc:
            errors.append(exc)

    def peeker() -> None:
        try:
            while not stop_readers.is_set():
                _ = manager.get_recent_meta_receipts()
        except BaseException as exc:
            errors.append(exc)

    def popper() -> None:
        try:
            while not stop_readers.is_set():
                batch = manager.pop_recent_meta_receipts()
                if batch:
                    with collected_lock:
                        collected.extend(e["meta"]["kdna_receipt"]["request_id"] for e in batch)
        except BaseException as exc:
            errors.append(exc)

    readers = [threading.Thread(target=peeker), threading.Thread(target=popper), threading.Thread(target=popper)]
    writers = [threading.Thread(target=writer, args=(w,)) for w in range(total_writers)]
    for t in readers + writers:
        t.start()
    for t in writers:
        t.join()
    stop_readers.set()
    for t in readers:
        t.join()

    # Drain any remaining receipts after writers finished.
    remaining = manager.pop_recent_meta_receipts()
    collected.extend(e["meta"]["kdna_receipt"]["request_id"] for e in remaining)

    assert not errors, errors
    assert len(collected) == len(expected_ids)
    assert set(collected) == expected_ids
    assert manager.get_recent_meta_receipts() == []
