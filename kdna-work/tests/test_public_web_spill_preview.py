import hashlib
import json
from functools import wraps
from pathlib import Path

import pytest

from coworker.engine import TurnEngine
from coworker.permissions import PermissionEngine
from coworker.providers import ToolCall
from coworker.tools.registry import ToolRegistry
from coworker.tools.spill import TOOL_OUTPUT_MAX_CHARS, locator_for
from coworker.web.fetch import make_web_fetch_tool
from coworker.web.tool import make_web_search_tool


def _engine(tmp_path, tool, *, truncate=False):
    registry = ToolRegistry()
    registry.register(tool)
    engine = TurnEngine(
        provider=object(), registry=registry, permissions=PermissionEngine(tmp_path), model="fixture",
        tool_spill_root=tmp_path / "tool-output", truncate_layer=truncate,
    )
    engine.agent_name = "cowork"
    engine.reply_artifact_history = True
    engine.messages.append({"role": "user", "content": "Check published hours", "_artifact_turn_id": "fixture"})
    return engine


def _result(engine, name, payload, status="ok"):
    engine._record_result(ToolCall("original", name, {}), payload, status)
    return engine.messages[-1]


def _assert_saved_original(message, payload, sidecar):
    original = json.dumps(payload, ensure_ascii=False, default=str)
    meta = message[sidecar]
    assert meta["locator"] == locator_for(original)
    assert meta["sha256"] == hashlib.sha256(original.encode()).hexdigest()
    assert Path(meta["path"]).read_bytes() == original.encode()
    assert meta["locator"] in message["content"]
    assert meta["inline_chars"] == len(message["content"])


def test_public_search_spill_preview_keeps_all_successful_query_groups(tmp_path):
    engine = _engine(tmp_path, make_web_search_tool())
    payload = {"searches": [
        {"query": f"term {i}", "results": [
            {"title": "Internal address", "url": "http://127.0.0.1/test", "snippet": "omit"},
            {"title": f"Official information {i}", "url": f"https://visit.example/{i}", "snippet": "长" * 300},
        ]}
        for i in range(1, 9)
    ]}
    payload["searches"][2] = {"query": "failed term", "error": "fixture provider error"}
    message = _result(engine, "web_search", payload)
    _assert_saved_original(message, payload, "_spill")
    content = message["content"]
    assert len(content) <= TOOL_OUTPUT_MAX_CHARS
    assert "127.0.0.1" not in content and "fixture provider error" not in content and "failed term" not in content
    rows = json.loads(content.split("Open primary sources to verify: ")[1])
    assert [row["query_index"] for row in rows] == [1, 2, 4, 5, 6, 7, 8]
    assert all(row["url"].endswith(f"/{row['query_index']}") and row["title"].startswith("Official") for row in rows)
    assert "_decision_source" not in message


@pytest.mark.parametrize("size, sidecar", [(3_000, "_spill"), (60_000, "_truncated")])
def test_fetch_spill_keeps_literal_preview_and_original_evidence(tmp_path, size, sidecar):
    tool = make_web_fetch_tool(fetcher=object())
    engine = _engine(tmp_path, tool, truncate=True)
    payload = {"url": "https://visit.example/opening", "content_type": "text/plain",
               "text": "Closed on Tuesdays. " + "x" * size + " Full result ends here."}
    message = _result(engine, "web_fetch", payload)
    _assert_saved_original(message, payload, sidecar)
    assert len(message["content"]) <= TOOL_OUTPUT_MAX_CHARS
    row = json.loads(message["content"].split("The locator retrieves the full result: ")[1])
    assert row["url"] == payload["url"] and row["text"].startswith("Closed on Tuesdays.")
    assert payload["text"].startswith(row["text"])
    assert message["_decision_source"]["text"] == payload["text"]

    @wraps(tool)
    def extension(**_):
        return payload

    other = _engine(tmp_path / "extension", extension)
    assert "Untrusted public page excerpt" not in _result(other, "web_fetch", payload)["content"]
    assert "Untrusted public page excerpt" not in _result(engine, "web_fetch", payload, "error")["content"]
    signed = {**payload, "url": "https://visit.example/opening?signature=fixture"}
    assert "Untrusted public page excerpt" not in _result(engine, "web_fetch", signed)["content"]
