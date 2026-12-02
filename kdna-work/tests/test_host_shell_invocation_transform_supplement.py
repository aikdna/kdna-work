"""Required transform/cold supplement. AUTHOR_NOT_RUN; no shell/model execution."""
from copy import deepcopy
import json

import pytest

from coworker import compaction
from coworker.providers import ToolCall
from coworker.server.manager import SessionManager


def produced(root, result, mode):
    (root / '.coworker').mkdir(parents=True)
    (root / '.coworker/config.toml').write_text(
        f'tool_output_spill = {str(mode != "inline").lower()}\n'
        f'truncate_layer = {str(mode == "truncated").lower()}\n')
    manager = SessionManager(workspace=root, data_dir=root / 'test-state')
    engine = manager.get_engine('transform-proof', agent='cowork', workspace=str(root))
    if mode == 'truncated':
        # Explicitly engage the REAL producer path; a fake sidecar is insufficient.
        engine.truncate_layer = True
        assert engine.tool_spill_root is not None
    call = ToolCall(id='transform-proof', name='run_shell', arguments={'command': 'synthetic-wrapper'})
    receipt = engine._tool_result_message(call, result,
        status='ok' if result['exit_code'] == 0 else 'error')
    expected = {'inline': None, 'spill': '_spill', 'truncated': '_truncated'}[mode]
    if expected is None:
        assert '_spill' not in receipt and '_truncated' not in receipt
    else:
        assert receipt.get(expected), 'must exercise the real host transform'
        other = '_truncated' if expected == '_spill' else '_spill'
        assert other not in receipt
    return engine, receipt


def history(receipt):
    return [{'role': 'assistant', 'content': None, 'tool_calls': [{
        'id': 'transform-proof', 'type': 'function', 'function': {
            'name': 'run_shell', 'arguments': '{"command":"synthetic-wrapper"}'}}]}, receipt]


def facts(messages):
    state = compaction.parse_working_state(compaction.extract_working_state(messages))
    return [json.loads(row) for row in state['executions']]


@pytest.mark.parametrize('code', [0, 1])
@pytest.mark.parametrize('mode', ['spill', 'truncated'])
def test_actual_transform_matches_inline_and_survives_json_roundtrip(tmp_path, mode, code):
    length = 6000 if mode == 'spill' else 60000
    result = {'command': 'synthetic-wrapper', 'exit_code': code, 'timed_out': False,
              'truncated': False, 'output': 'quoted child exit=1\n' + 'x' * length}
    if mode == 'truncated':
        assert len(json.dumps(result, ensure_ascii=False).encode('utf-8')) > 50000
    _inline_engine, inline = produced(tmp_path / 'inline', result, 'inline')
    engine, transformed = produced(tmp_path / 'transformed', result, mode)
    baseline = facts(history(inline))
    expected = 'executed_success' if code == 0 else 'executed_failure'
    assert len(baseline) == 1 and baseline[0]['execution'] == expected
    assert baseline[0]['exit_code'] == code
    assert facts(history(transformed)) == baseline
    original = deepcopy(transformed)
    cold = json.loads(json.dumps(history(transformed), ensure_ascii=False))
    assert facts(cold) == baseline
    assert cold[1]['_host_shell_invocation'] == transformed['_host_shell_invocation']
    assert 'child_exit_code' not in baseline[0] and 'business_pass' not in baseline[0]
    # Inspect both the fresh and reloaded canonical feeds, never call a provider.
    for canonical in [history(transformed), cold]:
        engine.messages = canonical
        outbound = engine._outbound_messages()
        assert all('_host_shell_invocation' not in message for message in outbound)
        assert all('_spill' not in message and '_truncated' not in message for message in outbound)
    assert transformed == original
