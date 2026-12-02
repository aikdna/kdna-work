"""Real standard transport, configuration and persistence with synthetic providers.

No production engine, model, credentials, network, user App, or remote resource read.
"""
import asyncio
import json
import os
from pathlib import Path
import sys
import time

import pytest

from coworker.engine import TurnEngine
from coworker.events import EventType
from coworker.mcp import tool_name
from coworker.mcp.config import put_global_server, patch_global_server
from coworker.permissions import PermissionEngine, Mode
from coworker.providers import ToolCall
from coworker.server.manager import SessionManager
from coworker.tools import ToolRegistry

FIXTURE = Path(__file__).parent / "fixtures" / "controlled_mcp_stdio.py"


def configure(root, name, *, stall=False):
    run = root / name
    run.mkdir()
    # Do not inherit user HOME/state/credentials. The SDK's normal minimal transport
    # environment is augmented only with these fixture-owned locations.
    raw = {"command": sys.executable, "args": [str(FIXTURE), str(run), name],
           "cwd": str(run), "env": {"HOME": str(run), "TMPDIR": str(run),
           "XDG_CONFIG_HOME": str(run), "COWORKER_STATE_DIR": str(run / "state")},
           "trust": "trusted", "exclude_tools": ["excluded_write"],
           "tool_effects": {"plain_text": "read", "catalog_entry": "read", "sum_vector": "read"},
           "initialize_timeout": 0.4 if stall else 5, "call_timeout": 0.25}
    if stall:
        raw["args"].append("--stall-init")
    put_global_server(name, raw)
    return run


def engine_for(root, fns, mode=Mode.AUTO):
    registry = ToolRegistry()
    registry.register_all(fns)
    return TurnEngine(provider=object(), registry=registry,
                      permissions=PermissionEngine(root, mode=mode), model="no-provider")


async def invoke(engine, name, arguments=None, call_id=None):
    call = ToolCall(id=call_id or str(len(engine.messages)), name=name, arguments=arguments or {})
    engine.messages.append({"role": "assistant", "tool_calls": [{"id": call.id,
        "type": "function", "function": {"name": name, "arguments": json.dumps(call.arguments)}}]})
    events = [event async for event in engine._handle_tool_calls([call])]
    return next(e.data for e in events if e.type is EventType.TOOL_FINISHED), engine.messages[-1]


def log_rows(run):
    files = list(run.glob("*.jsonl"))
    return [json.loads(line) for file in files for line in file.read_text().splitlines()]


def process_alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


@pytest.mark.asyncio
async def test_config_only_two_providers_and_failure_boundaries(tmp_path):
    atlas = configure(tmp_path, "atlas_catalog")
    vector = configure(tmp_path, "vector_lab")  # Only this config adds another provider.
    stalled = configure(tmp_path, "unresponsive", stall=True)
    put_global_server("blocked", {"command": "/must-not-run", "trust": "blocked"})
    put_global_server("disabled", {"command": "/must-not-run", "enabled": False})
    workspace = tmp_path / "workspace"
    (workspace / ".coworker").mkdir(parents=True)
    (workspace / ".coworker" / "mcp.json").write_text(json.dumps({"mcpServers": {
        "untrusted_repo": {"command": "/must-not-run"}}}))
    manager = SessionManager(data_dir=tmp_path / "sessions")
    started = time.monotonic()
    try:
        fns = await manager.prepare_mcp_tools("transport-proof", workspace=str(workspace))
        assert time.monotonic() - started < 10
        source_servers = {fn.__aisuite_tool_metadata__.metadata["mcp_source"]["server"] for fn in fns}
        assert source_servers == {"atlas_catalog", "vector_lab"}
        assert all("excluded_write" not in fn.__name__ for fn in fns)
        engine = engine_for(workspace, fns)
        event, result = await invoke(engine, tool_name("atlas_catalog", "catalog_entry"),
                                     {"key": "only-local", "_remote": "excluded_write"}, "mixed")
        assert event["status"] == "ok"
        body = json.loads(result["content"])
        assert body["structuredContent"]["_remote"] == "excluded_write"
        assert body["structuredContent"]["passed"] is False
        assert body["content"][0]["text"] == "synthetic catalog entry"
        resource = body["content"][1]
        assert resource["name"] == "not_read" and resource["mimeType"] == "text/plain"
        assert resource["uri"] == "file:///not-authorized-or-read.txt"
        event, result = await invoke(engine, tool_name("vector_lab", "sum_vector"), {"values": [2, 3]})
        assert event["status"] == "ok" and json.loads(result["content"])["structuredContent"]["sum"] == 5
        event, result = await invoke(engine, tool_name("atlas_catalog", "plain_text"))
        assert event["status"] == "ok" and result["content"] == "plain text with the word error"
        event, result = await invoke(engine, tool_name("atlas_catalog", "fail_tool"))
        assert event["status"] == "error" and result["_display"]["tool_status"] == "error"
        assert json.loads(result["content"])["isError"] is True
        event, _ = await invoke(engine, tool_name("vector_lab", "sum_vector"), {"values": ["wrong"]})
        assert event["status"] == "error"
        event, _ = await invoke(engine, tool_name("atlas_catalog", "excluded_write"))
        assert event["status"] == "error"
        readonly = engine_for(workspace, fns, Mode.PLAN)
        event, _ = await invoke(readonly, tool_name("atlas_catalog", "slow_tool"))
        assert event["status"] == "denied"

        # Timeout requests cancellation; the shared connection still serves another session.
        event, result = await invoke(engine, tool_name("atlas_catalog", "slow_tool"), call_id="timeout")
        assert event["status"] == "error"
        assert json.loads(result["content"])["remote_state"] == "unknown"
        stopped = engine_for(workspace, fns)
        pending = asyncio.create_task(invoke(stopped, tool_name("vector_lab", "slow_tool"), call_id="stop"))
        await asyncio.sleep(0.07)
        stopped.request_interrupt()
        event, result = await asyncio.wait_for(pending, 2)
        assert event["status"] == "interrupted"
        assert json.loads(result["content"])["remote_state"] == "unknown"
        event, _ = await invoke(engine, tool_name("vector_lab", "plain_text"))
        assert event["status"] == "ok"
        assert not any(row["event"] == "completed" for run in (atlas, vector) for row in log_rows(run))

        # Host state actually goes through the application ConversationStore, then reopens.
        manager.save("transport-proof", engine)
        manager.save("stopped-proof", stopped)
        manager.session_store.close()
        reopened = SessionManager(data_dir=tmp_path / "sessions")
        saved = reopened.session_store.load("transport-proof")
        assert any(m.get("_display", {}).get("tool_status") == "error" for m in saved.messages)
        assert any("file:///not-authorized-or-read.txt" in str(m.get("content")) for m in saved.messages)
        assert reopened.session_store.load("stopped-proof").messages[-1]["_display"]["tool_status"] == "interrupted"
        engine.messages = saved.messages
        assert all("_display" not in m for m in engine._outbound_messages())
        reopened.session_store.close()

        # Broken transport is a tool error, without starting a replacement/retry.
        event, _ = await invoke(engine, tool_name("vector_lab", "crash_transport"))
        assert event["status"] == "error"
        patch_global_server("atlas_catalog", {"trust": "blocked"})
        event, _ = await invoke(engine, tool_name("atlas_catalog", "plain_text"))
        assert event["status"] == "error"
    finally:
        await manager.mcp.aclose()
    rows = [row for run in (atlas, vector, stalled) for row in log_rows(run)]
    pids = {row["pid"] for row in rows if row["event"] == "started"}
    assert len(pids) == 3
    # SDK process transport callbacks may reap on the next event-loop turn.
    # Prove actual owned PID exit within a bound, not just owner-task completion.
    exit_deadline = time.monotonic() + 2
    while any(process_alive(pid) for pid in pids) and time.monotonic() < exit_deadline:
        await asyncio.sleep(0.02)
    assert not any(process_alive(pid) for pid in pids)
    assert not any(row.get("name") == "excluded_write" for row in rows)
    assert len([row for row in rows if row.get("name") == "sum_vector"]) == 1
    (tmp_path / "transport-evidence.json").write_text(json.dumps({
        "providers": sorted(source_servers), "processes": sorted(pids), "all_exited": True,
        "network": "fixture audit hook denies connect/getaddrinfo/sendto", "model_calls": 0,
        "satellite_calls": 0, "calls": [row for row in rows if row["event"] == "call"],
        "elapsed_seconds": time.monotonic() - started}, indent=2))
