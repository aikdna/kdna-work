"""An existing foreground conversation refreshes MCP only before its next turn."""
import asyncio
import json
from copy import deepcopy
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from mcp.types import Tool, CallToolResult, TextContent

from coworker.mcp.client import _Conn
from coworker.mcp.config import load_mcp_servers, put_global_server, patch_global_server
from coworker.providers import AssistantTurn, ProviderClient, ModelCapabilities, ToolCall
from coworker.server import SessionManager, create_app
from test_prompt_identity import until


TOOLS = [Tool(name=name, inputSchema={"type": "object", "properties": {}})
         for name in ("snapshot", "screenshot")]


class Capture(ProviderClient):
    def __init__(self):
        self.requests = []
        self.search_next = False

    def complete(self, **kwargs):
        self.requests.append(deepcopy(kwargs))
        if self.search_next:
            self.search_next = False
            return AssistantTurn(tool_calls=[ToolCall(
                'discover-audit', 'search_tools',
                {'query': 'mcp__audit__snapshot mcp__audit__screenshot'},
            )], finish_reason='tool_calls')
        return AssistantTurn(text="test reply", finish_reason="stop")

    def capabilities(self, model):
        return ModelCapabilities()


def manager_for(tmp_path):
    manager = SessionManager(data_dir=tmp_path / "state", workspace=tmp_path, provider=Capture())
    manager._maybe_autotitle = lambda _: None
    return manager


def install(manager, server, identity="transport"):
    calls = []
    async def call_tool(name, arguments):
        calls.append((name, arguments))
        return CallToolResult(content=[TextContent(type="text", text=identity)])
    conn = _Conn(SimpleNamespace(call_tool=call_tool), TOOLS, server)
    manager.mcp._conns[server.name] = conn
    return conn, calls


def configure(manager, *, command="NEVER_STARTED", include=None):
    put_global_server("audit", {"command": command, "trust": "gated", "include_tools": include})
    return load_mcp_servers(secrets=manager.secrets)[0]


async def refresh(manager, sid, engine):
    token = manager.claim_work_turn(sid, engine)
    assert token is not None
    try:
        return await manager.refresh_claimed_mcp_tools(sid, engine, token)
    finally:
        manager.mark_idle(sid)


def test_same_websocket_sees_new_tools_on_next_turn_without_new_engine(tmp_path):
    manager = manager_for(tmp_path)
    with TestClient(create_app(manager)) as client:
        with client.websocket_connect('/ws/session/same?agent=cowork') as ws:
            until(ws, 'ready')
            engine = manager._engines['same']
            assert engine.tool_loading == 'codemode'
            permissions = engine.permissions
            host = engine.registry.get('write_file')
            ws.send_json({'type': 'user_message', 'text': 'first'})
            until(ws, 'turn_done')
            original = deepcopy(engine.messages)
            server = configure(manager)
            _, remote_calls = install(manager, server)
            first_new_request = len(manager.provider.requests)
            manager.provider.search_next = True
            ws.send_json({'type': 'user_message', 'text': 'second'})
            until(ws, 'turn_done')
            assert manager._engines['same'] is engine and engine.permissions is permissions
            assert engine.registry.get('write_file') is host
            assert engine.messages[:len(original)] == original
            advertised = manager.provider.requests[first_new_request]
            catalog = advertised['messages'][0]['content']
            assert 'mcp__audit__snapshot' in catalog and 'mcp__audit__screenshot' in catalog
            assert 'search_tools' in {t['function']['name'] for t in advertised['tools']}
            assert len(manager.provider.requests) == first_new_request + 2
            search_receipts = [json.loads(m['content'])
                               for m in manager.provider.requests[-1]['messages']
                               if m.get('role') == 'tool'
                               and m.get('tool_call_id') == 'discover-audit']
            assert len(search_receipts) == 1
            receipt = search_receipts[0]
            expected_names = {'mcp__audit__snapshot', 'mcp__audit__screenshot'}
            assert receipt.get('ok') is True and receipt['count'] == 2, receipt
            assert {hit['name'] for hit in receipt['tools']} == expected_names
            for hit in receipt['tools']:
                assert hit['schema'] == engine.registry.get(hit['name']).schema
                assert hit['description'] == ''  # The MCP schema legitimately omitted it.
            assert expected_names <= engine._turn_tool_loads
            assert remote_calls == [], 'search must not execute the discovered remote tools'
            tools = {tool['function']['name'] for tool in manager.provider.requests[-1]['tools']}
            assert expected_names <= tools
            for name in ('mcp__audit__snapshot', 'mcp__audit__screenshot'):
                spec = engine.registry.get(name)
                decision = engine.permissions.evaluate(name, {}, spec.metadata)
                assert not decision.allowed and decision.needs_user
            patch_global_server('audit', {'enabled': False})
            ws.send_json({'type': 'user_message', 'text': 'third'})
            until(ws, 'turn_done')
            assert not any(name.startswith('mcp__audit__') for name in engine.registry.names())
            after_disable = manager.provider.requests[-1]
            assert 'mcp__audit__' not in after_disable['messages'][0]['content']
            assert not any(t['function']['name'].startswith('mcp__audit__')
                           for t in after_disable['tools'])
            ws.send_json({'type': 'user_message', 'text': 'unchanged pool'})
            until(ws, 'turn_done')
            assert manager.provider.requests[-1]['messages'][0] == after_disable['messages'][0]
            assert engine.messages[:len(original)] == original


@pytest.mark.parametrize('change', ['reload', 'replacement', 'shutdown', 'disabled'])
async def test_old_callable_never_follows_changed_connection(tmp_path, change):
    manager = manager_for(tmp_path)
    server = configure(manager)
    conn, calls = install(manager, server, 'original')
    tools = await manager.prepare_mcp_tools('original', workspace=str(tmp_path))
    if change == 'reload':
        await manager.reload_mcp()
        _, new_calls = install(manager, server, 'new')
    elif change == 'replacement':
        changed = deepcopy(server)
        changed.command = 'OTHER_WORKSPACE'
        _, new_calls = install(manager, changed, 'other')
    elif change == 'shutdown':
        conn.shutdown.set()
        new_calls = []
    else:
        patch_global_server('audit', {'enabled': False})
        new_calls = []
    with pytest.raises(PermissionError, match='MCP source changed'):
        await asyncio.to_thread(tools[0])
    assert calls == new_calls == []
    await manager.mcp.aclose()


async def test_source_change_retires_only_affected_mcp_grants(tmp_path):
    manager = manager_for(tmp_path)
    server = configure(manager)
    install(manager, server)
    tools = await manager.prepare_mcp_tools('same', workspace=str(tmp_path), agent='cowork')
    engine = manager.get_engine('same', agent='cowork', extra_tools=tools)
    engine.permissions.session_allow_tools.update({'write_file', 'mcp__audit__snapshot'})
    assert await refresh(manager, 'same', engine)
    assert 'mcp__audit__snapshot' in engine.permissions.session_allow_tools
    changed = configure(manager, command='DIFFERENT_SOURCE')
    install(manager, changed)
    assert await refresh(manager, 'same', engine)
    assert engine.permissions.session_allow_tools == {'write_file'}
    await manager.mcp.aclose()


async def test_preparation_stop_keeps_old_registry_and_releases_on_idle(tmp_path, monkeypatch):
    manager = manager_for(tmp_path)
    engine = manager.get_engine('same', agent='cowork')
    original = engine.registry.names()
    entered, release = asyncio.Event(), asyncio.Event()
    async def slow(*args, **kwargs):
        entered.set()
        await release.wait()
        return []
    monkeypatch.setattr(manager, '_collect_mcp_tools', slow)
    token = manager.claim_work_turn('same', engine)
    task = asyncio.create_task(manager.refresh_claimed_mcp_tools('same', engine, token))
    await entered.wait()
    assert manager.claim_work_turn('same', engine) is None
    engine.request_interrupt()
    release.set()
    assert await task is False
    assert engine.registry.names() == original and manager.provider.requests == []
    manager.mark_idle('same')
    assert manager.claim_work_turn('same', engine) is not None
    manager.mark_idle('same')


def test_websocket_stop_during_preparation_is_received_before_model_start(tmp_path, monkeypatch):
    import threading
    manager = manager_for(tmp_path)
    entered = threading.Event()
    async def slow(*args, **kwargs):
        entered.set()
        for _ in range(200):
            if manager._engines['stop']._cancel.is_set():
                return []
            await asyncio.sleep(.01)
        pytest.fail('receive loop did not process Stop during preparation')
    with TestClient(create_app(manager)) as client:
        with client.websocket_connect('/ws/session/stop?agent=cowork') as ws:
            until(ws, 'ready')
            monkeypatch.setattr(manager, '_collect_mcp_tools', slow)
            ws.send_json({'type': 'user_message', 'text': 'must not start'})
            assert entered.wait(2)
            ws.send_json({'type': 'interrupt'})
            rejection = until(ws, 'input_rejected')
            assert rejection['data']['code'] == 'turn_preparation_refused'
            until(ws, 'turn_done')
    assert manager.provider.requests == [] and not manager.is_running('stop')


async def test_config_change_does_not_retire_other_running_sessions_connection(tmp_path, monkeypatch):
    manager = manager_for(tmp_path)
    server = configure(manager)
    conn, _ = install(manager, server)
    tools = await manager.prepare_mcp_tools('busy', workspace=str(tmp_path), agent='cowork')
    busy = manager.get_engine('busy', agent='cowork', extra_tools=tools)
    waiting = manager.get_engine('waiting', agent='cowork')
    manager.try_mark_running('busy')
    configure(manager, command='NEW_CONFIG')
    assert await refresh(manager, 'waiting', waiting)
    assert manager.mcp._conns['audit'] is conn and not conn.shutdown.is_set()
    assert busy.registry.get('mcp__audit__snapshot') is not None
    assert waiting.registry.get('mcp__audit__snapshot') is None
    manager.mark_idle('busy')
    original_ensure = manager.mcp.ensure
    async def controlled(server, **kwargs):
        if 'audit' not in manager.mcp._conns:
            install(manager, server, 'new')
        return await original_ensure(server, **kwargs)
    monkeypatch.setattr(manager.mcp, 'ensure', controlled)
    assert await refresh(manager, 'waiting', waiting)
    assert manager.mcp._conns['audit'] is not conn
    assert waiting.registry.get('mcp__audit__snapshot') is not None
    await manager.mcp.aclose()


@pytest.mark.parametrize('change', ['engine', 'workspace', 'released', 'runtime'])
async def test_invalidated_preparation_never_replaces_registry(tmp_path, monkeypatch, change):
    manager = manager_for(tmp_path)
    engine = manager.get_engine('same', agent='cowork')
    original = engine.registry._tools
    entered, release = asyncio.Event(), asyncio.Event()
    async def slow(*args, **kwargs):
        entered.set()
        await release.wait()
        return []
    monkeypatch.setattr(manager, '_collect_mcp_tools', slow)
    token = manager.claim_work_turn('same', engine)
    task = asyncio.create_task(manager.refresh_claimed_mcp_tools('same', engine, token))
    await entered.wait()
    if change == 'engine':
        manager._engines.pop('same')
    elif change == 'workspace':
        engine.roots = [SimpleNamespace(path=tmp_path/'different')]
    elif change == 'released':
        manager.mark_idle('same')
    else:
        def expired():
            raise PermissionError('expired')
        engine.runtime_guard = expired
    release.set()
    if change == 'runtime':
        with pytest.raises(PermissionError):
            await task
    else:
        assert await task is False
    assert engine.registry._tools is original
    manager.mark_idle('same')


async def test_cold_reopen_cannot_reuse_name_only_mcp_grants_for_changed_source(tmp_path):
    manager = manager_for(tmp_path)
    server = configure(manager)
    install(manager, server)
    tools = await manager.prepare_mcp_tools('same', workspace=str(tmp_path), agent='cowork')
    engine = manager.get_engine('same', agent='cowork', extra_tools=tools)
    engine.permissions.session_allow_tools.update({'write_file', 'mcp__audit__snapshot', 'mcp_h_old'})
    engine.permissions.session_allow_commands.add('echo approved')
    manager.save('same', engine)
    await manager.mcp.aclose()
    fresh = manager_for(tmp_path)
    install(fresh, configure(fresh, command='REPLACED_EXECUTABLE'))
    tools = await fresh.prepare_mcp_tools('same', agent='cowork')
    reopened = fresh.get_engine('same', extra_tools=tools)
    assert reopened.permissions.session_allow_tools == {'write_file'}
    assert reopened.permissions.session_allow_commands == {'echo approved'}
    spec = reopened.registry.get('mcp__audit__snapshot')
    decision = reopened.permissions.evaluate(spec.name, {}, spec.metadata)
    assert not decision.allowed and decision.needs_user
    await fresh.mcp.aclose()


def test_websocket_ready_never_blocks_on_cold_mcp_connect_and_attaches_on_first_turn(tmp_path, monkeypatch):
    """Cold/slow MCP servers must not stall WebSocket `ready`; they connect before Turn 1."""
    import time

    manager = manager_for(tmp_path)
    server = configure(manager, command="SLOW_COLD_MCP")
    ensure_calls = []

    async def fake_ensure(srv, *, interactive=False):
        ensure_calls.append(srv.name)
        conn, _ = install(manager, srv, identity="lazy-turn1")
        return conn

    monkeypatch.setattr(manager.mcp, "ensure", fake_ensure)

    with TestClient(create_app(manager)) as client:
        t0 = time.monotonic()
        with client.websocket_connect('/ws/session/cold-mcp?agent=cowork') as ws:
            ready = until(ws, 'ready')
            elapsed = time.monotonic() - t0
            assert ready['data']['mode'] == 'interactive'
            assert ensure_calls == [], 'WS ready must not block on cold MCP server startup'
            assert elapsed < 2.0

            # Sending the first user message still connects and exposes the MCP server's tools.
            ws.send_json({'type': 'user_message', 'text': 'hello with mcp'})
            until(ws, 'turn_done')
            assert ensure_calls == [server.name]
            engine = manager._engines['cold-mcp']
            assert engine.registry.get('mcp__audit__snapshot') is not None
            assert 'mcp__audit__snapshot' in manager.provider.requests[-1]['messages'][0]['content']

