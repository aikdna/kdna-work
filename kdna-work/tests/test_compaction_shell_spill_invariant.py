"""Public invariant: output offloading cannot erase the same host wrapper outcome."""
import json

import pytest

from coworker import compaction
from coworker.providers import ToolCall
from coworker.server.manager import SessionManager
from coworker.tools.spill import TOOL_OUTPUT_MAX_CHARS


def message(tmp_path, result, spill):
    workspace = tmp_path / ('spill' if spill else 'inline')
    (workspace / '.coworker').mkdir(parents=True)
    (workspace / '.coworker/config.toml').write_text(
        f'tool_output_spill = {str(spill).lower()}\ntruncate_layer = false\n')
    manager = SessionManager(workspace=workspace, data_dir=workspace / 'test-state')
    engine = manager.get_engine('wrapper-proof', agent='cowork', workspace=str(workspace))
    call = ToolCall(id='wrapper-proof', name='run_shell', arguments={'command': 'synthetic-wrapper'})
    return engine._tool_result_message(call, result, status='ok' if result['exit_code'] == 0 else 'error')


def fact(receipt):
    proposal = {'role': 'assistant', 'content': None, 'tool_calls': [{
        'id': 'wrapper-proof', 'type': 'function',
        'function': {'name': 'run_shell', 'arguments': '{"command":"synthetic-wrapper"}'}}]}
    state = compaction.parse_working_state(compaction.extract_working_state([proposal, receipt]))
    return json.loads(state['executions'][0])


@pytest.mark.parametrize('code', [0, 1])
def test_spilled_host_wrapper_retains_inline_execution_outcome(tmp_path, code):
    result = {'command': 'synthetic-wrapper', 'exit_code': code, 'timed_out': False,
              'output': 'synthetic child exit=1\n' + 'x' * (TOOL_OUTPUT_MAX_CHARS * 3)}
    inline = message(tmp_path, result, False)
    spilled = message(tmp_path, result, True)
    assert spilled.get('_spill'), 'the real producer must actually offload this output'
    expected = 'executed_success' if code == 0 else 'executed_failure'
    assert fact(inline)['execution'] == expected
    observed = fact(spilled)
    assert observed['execution'] == expected, 'offloading erased the host wrapper terminal receipt'
    assert observed['exit_code'] == code
