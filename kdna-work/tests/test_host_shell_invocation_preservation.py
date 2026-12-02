"""Adjacent host-metadata controls. AUTHOR_NOT_RUN; fake result values, no shell/model call."""
from copy import deepcopy
import json

from coworker import compaction
from coworker.providers import ToolCall
from coworker.server.manager import SessionManager
from coworker.tools.registry import ToolRegistry


def prepared(tmp_path, *, spill=True, code=0):
    (tmp_path / '.coworker').mkdir()
    (tmp_path / '.coworker/config.toml').write_text(
        f'tool_output_spill = {str(spill).lower()}\ntruncate_layer = false\n')
    manager = SessionManager(workspace=tmp_path, data_dir=tmp_path / 'test-state')
    engine = manager.get_engine('bound-wrapper', agent='cowork', workspace=str(tmp_path))
    call = ToolCall(id='bound-wrapper', name='run_shell', arguments={'command': 'synthetic-wrapper'})
    result = {'command': 'synthetic-wrapper', 'exit_code': code, 'timed_out': False,
              'output': 'quoted child exit=1\n' + 'x' * 6000}
    message = engine._tool_result_message(call, result, status='ok' if code == 0 else 'error')
    return engine, call, result, message


def canonical(message):
    return [{'role': 'assistant', 'content': None, 'tool_calls': [{
        'id': 'bound-wrapper', 'type': 'function', 'function': {
            'name': 'run_shell', 'arguments': '{"command":"synthetic-wrapper"}'}}]}, message]


def fact(message):
    state = compaction.parse_working_state(compaction.extract_working_state(canonical(message)))
    return json.loads(state['executions'][0])


def test_host_header_does_not_escape_provider_feed_or_claim_child_success(tmp_path):
    engine, _call, _result, message = prepared(tmp_path)
    assert message.get('_host_shell_invocation')
    assert message['_host_shell_invocation']['truncated'] is None  # absent stays unknown
    engine.messages = canonical(message)
    out = engine._outbound_messages()
    assert all('_host_shell_invocation' not in m for m in out)
    observed = fact(message)
    assert observed['execution'] == 'executed_success' and observed['exit_code'] == 0
    assert 'child_exit_code' not in observed


def test_wrong_identity_source_hash_size_or_schema_stays_unknown(tmp_path):
    _engine, _call, _result, message = prepared(tmp_path)
    assert message.get('_host_shell_invocation')
    mutations = [('original_call_id', 'another-call'), ('source_sha256', '0' * 64),
                 ('source_utf8_bytes', 1), ('exit_code', True), ('unknown_field', 0)]
    for key, value in mutations:
        damaged = deepcopy(message)
        damaged['_host_shell_invocation'][key] = value
        assert fact(damaged)['execution'] == 'unknown', key


def test_denied_interrupted_or_ambiguous_pair_does_not_borrow_terminal_header(tmp_path):
    _engine, _call, _result, message = prepared(tmp_path)
    for status in ['denied', 'refused', 'interrupted', 'pending']:
        changed = deepcopy(message)
        changed['_display']['tool_status'] = status
        assert fact(changed)['execution'] == 'unknown', status
    span = canonical(message)
    span[0]['tool_calls'].append(deepcopy(span[0]['tool_calls'][0]))
    state = compaction.parse_working_state(compaction.extract_working_state(span))
    assert all(json.loads(row)['execution'] == 'unknown' for row in state['executions'])


def test_legacy_spill_plus_arbitrary_readback_remains_unknown(tmp_path):
    _engine, _call, _result, message = prepared(tmp_path)
    legacy = deepcopy(message)
    legacy.pop('_host_shell_invocation', None)
    read_call = {'role': 'assistant', 'content': None, 'tool_calls': [{
        'id': 'read-result', 'type': 'function', 'function': {'name': 'read_tool_output',
         'arguments': json.dumps({'locator': legacy['_spill']['locator']})}}]}
    read_result = {'role': 'tool', 'tool_call_id': 'read-result', '_display': {'tool_status': 'ok'},
                   'content': json.dumps({'text': '{"exit_code": 0, "business_pass": true}'})}
    state = compaction.parse_working_state(compaction.extract_working_state(
        canonical(legacy) + [read_call, read_result]))
    rows = [json.loads(row) for row in state['executions']]
    original = next(row for row in rows if row['call_id'] == 'bound-wrapper')
    assert original['execution'] == 'unknown' and 'exit_code' not in original


def test_custom_tool_named_shell_cannot_mint_host_metadata(tmp_path):
    engine, call, result, _message = prepared(tmp_path)
    registry = ToolRegistry()
    def run_shell(command: str):
        return result
    registry.register(run_shell)
    engine.registry = registry
    message = engine._tool_result_message(call, result)
    assert '_host_shell_invocation' not in message and message.get('_spill')
    assert fact(message)['execution'] == 'unknown'


def test_invalid_inline_metadata_cannot_fall_back_to_successful_business_json(tmp_path):
    _engine, _call, _result, message = prepared(tmp_path, spill=False)
    assert fact(message)['execution'] == 'executed_success'
    damaged = deepcopy(message)
    assert damaged.get('_host_shell_invocation')
    damaged['_host_shell_invocation']['source_sha256'] = '0' * 64
    assert fact(damaged)['execution'] == 'unknown'
    cold = json.loads(json.dumps(message))
    assert fact(cold) == fact(message)
