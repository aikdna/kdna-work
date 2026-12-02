"""Real approved foreground shell outcomes survive WS delivery and cold replay."""
import copy
import json
import shlex
import sys
import time

import pytest
from fastapi.testclient import TestClient

from coworker.providers import AssistantTurn, ModelCapabilities, ProviderClient, ToolCall
from coworker.server import SessionManager, create_app
from test_prompt_identity import receive, until


class ScriptedProvider(ProviderClient):
    """Only supplies tool calls; every tool and human decision uses production code."""

    def __init__(self):
        self.turns = []
        self.inputs = []

    def complete(self, *, messages, **kwargs):
        if messages and messages[0].get("content") == SessionManager._AUTOTITLE_PROMPT:
            return AssistantTurn(text="Shell runtime status test", finish_reason="stop")
        self.inputs.append(copy.deepcopy(messages))
        assert self.turns, "unexpected provider call"
        turn = self.turns.pop(0)
        return turn(messages) if callable(turn) else turn

    def capabilities(self, model):
        return ModelCapabilities()


def call(name, ident, **arguments):
    return AssistantTurn(
        tool_calls=[ToolCall(id=ident, name=name, arguments=arguments)],
        finish_reason="tool_calls",
    )


def done():
    return AssistantTurn(text="Deterministic tool probe complete.", finish_reason="stop")


def results(manager, sid):
    return {
        m["tool_call_id"]: m
        for m in manager.session_store.load(sid).messages
        if m["role"] == "tool"
    }


@pytest.mark.parametrize('case,status', [
    ('nonzero', 'error'), ('timeout', 'error'), ('success', 'ok'),
    ('shell-eof', 'error'), ('deny', 'denied'), ('interrupt', 'interrupted'),
])
def test_foreground_outcome_ws_and_cold_replay(tmp_path, monkeypatch, case, status):
    # This is the local-backend lane; macOS still applies its real native sandbox.
    # Select policy explicitly so this test never discovers/starts a container.
    monkeypatch.setenv("KDNWORK_EXECUTOR_BACKEND", "local")
    provider = ScriptedProvider()
    manager = SessionManager(data_dir=tmp_path / 'state', provider=provider)
    assert manager.set_scratch_base(str(tmp_path / 'scratch'))['ok']
    code = {'nonzero': "print('failure evidence'); raise SystemExit(7)",
            'timeout': 'import time; time.sleep(10)',
            'success': "print('actual success')", 'deny': "print('must not run')",
            'interrupt': "from pathlib import Path; import time; Path('started').touch(); time.sleep(10)"}
    eof_command = (
        "'once' | Add-Content side-effect.txt; Write-Output witness; exit"
        if sys.platform == 'win32' else
        'printf "once\\n" >> side-effect.txt; printf "witness\\n"; exit'
    )
    if case == 'shell-eof':
        command = eof_command
    elif sys.platform == 'win32':
        command = shlex.join([sys.executable, '-c', code[case]])
    else:
        # Outcome controls need only standard POSIX commands. The pytest Python
        # may live outside granted roots; do not widen the sandbox to read it.
        # Keep exit 7 in a subshell so the persistent shell can emit its trailer.
        command = {
            'nonzero': "(printf 'failure evidence\\n'; exit 7)",
            'timeout': 'sleep 10',
            'success': "printf 'actual success\\n'",
            'deny': "printf 'must not run\\n'",
            'interrupt': 'touch started && sleep 10',
        }[case]
    provider.turns = [call('run_shell', 'outcome', command=command,
                           timeout_seconds=1 if case == 'timeout' else 20), done()]
    sid = 'shell-outcome'
    try:
        with TestClient(create_app(manager)) as client:
            with client.websocket_connect(f'/ws/session/{sid}?agent=cowork') as ws:
                until(ws, 'ready')
                ws.send_json({'type': 'user_message', 'text': 'Run this isolated shell diagnostic.'})
                prompt = until(ws, 'permission_required')['data']
                assert prompt['tool'] == 'run_shell'
                ws.send_json({'type': 'approval', 'prompt_id': prompt['prompt_id'],
                              'decision': 'deny' if case == 'deny' else 'once'})
                if case == 'interrupt':
                    until(ws, 'tool_started')
                    marker = manager._provisioned_scratch(sid) / 'started'
                    deadline = time.monotonic() + 3
                    while not marker.exists() and time.monotonic() < deadline:
                        time.sleep(0.01)
                    assert marker.exists(), 'interrupt must target actual running shell'
                    ws.send_json({'type': 'interrupt'})
                events = []
                for _ in range(100):
                    event = receive(ws)
                    events.append(event)
                    assert event['type'] != 'error', event
                    if event['type'] == 'turn_done':
                        break
                else:
                    pytest.fail('turn did not settle')
            message = results(manager, sid)['outcome']
            assert message['_display']['tool_status'] == status
            assert [e['data']['status'] for e in events if e['type'] == 'tool_finished'] == [status]
            if case != 'deny':
                payload = json.loads(message['content'])
                assert payload['command'] == command
                if case != 'shell-eof':
                    assert 'completion_state' not in payload
                    assert 'completion_reason' not in payload
                if case == 'nonzero':
                    assert payload['exit_code'] == 7 and 'failure evidence' in payload['output']
                elif case == 'success':
                    assert payload['exit_code'] == 0 and 'actual success' in payload['output']
                elif case == 'timeout':
                    assert payload['timed_out'] is True
                elif case == 'shell-eof':
                    assert payload['exit_code'] is None and not payload['timed_out']
                    assert payload['completion_state'] == 'unknown'
                    assert payload['completion_reason'] == 'stream_eof'
                    assert 'witness' in payload['output']
                    assert 'before deciding whether to retry' in payload['error']
                    effect = manager._provisioned_scratch(sid) / 'side-effect.txt'
                    assert effect.read_text().splitlines() == ['once']
                    model_results = [m for feed in provider.inputs for m in feed
                                     if m.get('role') == 'tool' and m.get('tool_call_id') == 'outcome']
                    assert model_results, 'reason must reach the provider, not only GUI metadata'
                    assert json.loads(model_results[-1]['content']) == payload
                else:
                    assert payload['error'] == 'interrupted by user'
        reopened = SessionManager(data_dir=manager.data_dir, provider=ScriptedProvider())
        assert results(reopened, sid)['outcome'] == message
        if case == 'shell-eof':
            assert effect.read_text().splitlines() == ['once']
        assert not any(m.get('kind') == 'tool_executing'
                       for m in reopened.session_store.load(sid).messages)
    finally:
        for engine in manager._engines.values():
            engine.executor.close()


def test_explicit_foreground_start_error_preserves_payload(tmp_path):
    """Rare executor startup failure; no process is fabricated as a successful run."""
    from coworker.tools import ToolRegistry
    from coworker.tools.registry import ToolExecutionError
    from coworker.tools.shell import shell_tools

    payload = {'exit_code': None, 'error': 'shell not running', 'output': '', 'timed_out': False}

    class FailedExecutor:
        cwd = str(tmp_path)

        def run(self, command, timeout=None):
            return payload

    registry = ToolRegistry()
    registry.register_all(shell_tools(FailedExecutor()))
    with pytest.raises(ToolExecutionError) as raised:
        registry.execute('run_shell', {'command': 'echo never'})
    assert raised.value.payload is payload and raised.value.status == 'error'
