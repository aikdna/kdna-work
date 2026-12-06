"""Returned spill pages must reach the next provider request, with bounded continuation."""
from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path

from coworker.tools import schema as ai
import pytest

from coworker.engine import TurnEngine
from coworker.permissions import PermissionEngine
from coworker.providers import AssistantTurn, ModelCapabilities, ProviderClient, ToolCall
from coworker.tools import ToolRegistry
from coworker.tools.spill import SPILL_READ_MAX_CHARS, maybe_spill, read_spilled, spill_tools


class RetrievalProvider(ProviderClient):
    """Follow exactly the locator instruction and inspect what the next call sees."""
    def __init__(self):
        self.calls = 0
        self.received = []

    def capabilities(self, model):
        return ModelCapabilities()

    def complete(self, *, model, messages, tools=None, **settings):
        self.calls += 1
        results = [m for m in messages if m.get("role") == "tool"]
        if self.calls == 1:
            return AssistantTurn(tool_calls=[ToolCall(id="source", name="read_fixture", arguments={})],
                                 finish_reason="tool_calls")
        if self.calls == 2:
            locator = re.search(r"spill:[0-9a-f]{16}", str(results[-1]["content"])).group(0)
            return AssistantTurn(tool_calls=[ToolCall(id="retrieve", name="read_tool_output",
                                                       arguments={"locator": locator})],
                                 finish_reason="tool_calls")
        self.received = results
        return AssistantTurn(text="scripted stop", finish_reason="stop")


@pytest.mark.parametrize("body", ["target body " * 500, "中文目标内容" * 2000, "\x01" * 9000])
def test_default_retrieval_reaches_next_provider_request(tmp_path, body):
    registry = ToolRegistry()
    def read_fixture() -> str:
        """Read a synthetic fixture."""
        return body
    registry.register(read_fixture, metadata=ai.ToolMetadata(
        category="read", risk_level="low", capabilities=["read"], requires_approval=False))
    registry.register_all(spill_tools(tmp_path / "spill"))
    provider = RetrievalProvider()
    engine = TurnEngine(provider=provider, registry=registry,
                        permissions=PermissionEngine(workspace_root=tmp_path),
                        model="scripted", tool_spill_root=tmp_path / "spill",
                        truncate_layer=True, max_iterations=5)
    engine.compaction_settings = lambda: {"enabled": False}
    async def drive():
        return [event async for event in engine.run("Read the synthetic content.")]
    asyncio.run(drive())
    assert provider.calls == 3
    page = json.loads(provider.received[-1]["content"])
    original = Path(next(m["_spill"]["path"] for m in engine.messages if m.get("_spill"))).read_text()
    assert page["text"] == original[:SPILL_READ_MAX_CHARS]
    assert page["end"] == min(len(original), SPILL_READ_MAX_CHARS)
    assert "_spill" not in [m for m in engine.messages if m.get("role") == "tool"][-1]


@pytest.mark.parametrize("requested", [None, 20000, 100000, 10**9])
def test_pages_have_a_hard_limit_and_reassemble_exactly(tmp_path, requested):
    body = "中文\n\x01" * 17000
    _inline, meta = maybe_spill(body, root=tmp_path)
    assert meta is not None
    pieces, cursor = [], 0
    for _ in range(10):
        page = read_spilled(meta["locator"], root=tmp_path, start=cursor, max_chars=requested)
        assert len(page["text"]) <= SPILL_READ_MAX_CHARS
        assert page["start"] == cursor
        assert page["end"] == cursor + len(page["text"])
        pieces.append(page["text"])
        if not page["has_more"]:
            assert page["next_start"] is None
            break
        assert page["next_start"] == page["end"] > cursor
        cursor = page["next_start"]
    assert "".join(pieces) == body


def test_explicit_short_page_and_invalid_locator_remain_explicit(tmp_path):
    _, meta = maybe_spill("x" * 3000, root=tmp_path)
    page = read_spilled(meta["locator"], root=tmp_path, start=100, max_chars=37)
    assert page["text"] == "x" * 37
    assert page["next_start"] == 137
    assert "error" in read_spilled("spill:not-a-real-id", root=tmp_path)
