"""One approval belongs to one server call instance, including same-text calls."""
import asyncio

import pytest

from coworker.engine import ApprovalOutcome, TurnEngine
from coworker.hooks import HookRegistry
from coworker.permissions import ActionApprovalStore, ActionBindingError, PermissionEngine
from coworker.providers import ToolCall
from coworker.tools import ToolRegistry
from coworker.tools.registry import ToolExecutionError
from coworker.tools.shell import shell_tools
from test_action_binding import _Recorder
from test_engine import ScriptedProvider


def make_engine(tmp_path, *, recovery=None, hook=None):
    executor = _Recorder(tmp_path)
    approvals = ActionApprovalStore()
    registry = ToolRegistry()
    registry.register_all(shell_tools(executor, approvals=approvals, recovery=recovery))
    requests = []
    async def approve(request):
        requests.append(request)
        return ApprovalOutcome.ONCE
    engine = TurnEngine(provider=ScriptedProvider([]), registry=registry,
                        permissions=PermissionEngine(workspace_root=tmp_path), model='synthetic',
                        approver=approve, hook_registry=hook or HookRegistry())
    engine.approvals, engine.executor = approvals, executor
    return engine, executor, approvals, requests


@pytest.mark.parametrize('same', [False, True])
def test_two_once_approvals_in_one_batch_are_not_last_tool_wins(tmp_path, same):
    engine, executor, approvals, requests = make_engine(tmp_path)
    commands = ['printf first > first.txt', 'printf first > first.txt' if same else 'printf second > second.txt']
    calls = [ToolCall(id='provider-reused-id', name='run_shell', arguments={'command': command}) for command in commands]
    async def run():
        return [event async for event in engine._handle_tool_calls(calls)]
    events = asyncio.run(run())
    assert len(requests) == 2
    assert executor.calls == commands
    assert [e.data['status'] for e in events if e.type.value == 'tool_finished'] == ['ok', 'ok']
    assert len({binding.token for binding in approvals.bindings}) == 2
    assert all(binding.consumed for binding in approvals.bindings)


@pytest.mark.parametrize('background', [False, True])
def test_registry_refusals_are_errors_not_successful_payloads(tmp_path, background):
    engine, executor, _, _ = make_engine(tmp_path)
    with pytest.raises(ToolExecutionError) as exc:
        engine.registry.execute('run_shell', {'command':'echo unapproved', 'run_in_background':background})
    assert exc.value.status == 'error' and exc.value.payload['refused']
    assert exc.value.payload['reason'] == 'no_approval'
    assert executor.calls == []


def test_unapproved_recoverable_delete_does_not_touch_source(tmp_path):
    from coworker.recovery import RecoveryStore
    source = tmp_path / 'proof.txt'
    source.write_bytes(b'untouched')
    recovery = RecoveryStore(root=tmp_path/'recovery')
    engine, executor, approvals, _ = make_engine(tmp_path, recovery=recovery)
    try:
        engine.registry.execute('run_shell', {'command':'rm proof.txt'})
    except ToolExecutionError:
        pass
    assert source.exists() and source.read_bytes() == b'untouched'
    assert executor.calls == []
    # Once approved, the original recoverable route still works without shell.
    binding = approvals.approve('run_shell', {'command':'rm proof.txt'}, cwd=str(tmp_path), env={})
    result = engine.registry.execute('run_shell', {'command':'rm proof.txt'})
    assert result['recoverable'] and result['exit_code'] == 0
    assert not source.exists() and binding.consumed and executor.calls == []


@pytest.mark.parametrize('blocked', ['hook', 'cancel'])
def test_approved_but_unexecuted_bindings_are_retired(tmp_path, blocked):
    hooks = HookRegistry()
    if blocked == 'hook':
        hooks.register({'hook_point':'pre_tool_call','name':'decline','when':{'tool':'run_shell'},'action':'block','reason':'test'})
    engine, executor, approvals, _ = make_engine(tmp_path, hook=hooks)
    async def run():
        events = []
        async for event in engine._handle_tool_calls([ToolCall(id='x',name='run_shell',arguments={'command':'printf data > file'})]):
            events.append(event)
            if blocked == 'cancel' and event.type.value == 'permission_required':
                # Cancel only after the human approved, before actual execution.
                async def approve(_):
                    engine._cancel.set()
                    return ApprovalOutcome.ONCE
                engine.approver = approve
        return events
    asyncio.run(run())
    assert executor.calls == []
    assert approvals.pending() == []


def test_binding_requires_same_store_object_and_atomic_single_consumption(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from dataclasses import replace

    store = ActionApprovalStore()
    kwargs = dict(cwd=str(tmp_path), env={})
    binding = store.approve('run_shell', {'command': 'echo exact'}, **kwargs)
    for foreign_store, foreign_binding in [(ActionApprovalStore(), binding), (store, replace(binding))]:
        with pytest.raises(ActionBindingError, match='foreign_approval'):
            foreign_store.verify('run_shell', {'command': 'echo exact'}, binding=foreign_binding, **kwargs)
    def consume():
        try:
            store.verify('run_shell', {'command': 'echo exact'}, binding=binding, **kwargs)
            return 'verified'
        except ActionBindingError as exc:
            return exc.reason
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(lambda _: consume(), range(2))) == ['already_used', 'verified']


def test_legacy_multiple_pending_never_selects_by_tool_or_matching_text(tmp_path):
    store = ActionApprovalStore()
    kwargs = dict(cwd=str(tmp_path), env={})
    first = store.approve('run_shell', {'command': 'echo first'}, **kwargs)
    second = store.approve('run_shell', {'command': 'echo second'}, **kwargs)
    with pytest.raises(ActionBindingError, match='ambiguous_approval'):
        store.verify('run_shell', {'command': 'echo second'}, **kwargs)
    assert not first.consumed and not second.consumed
    store.verify('run_shell', {'command': 'echo first'}, binding=first, **kwargs)
    store.verify('run_shell', {'command': 'echo second'}, **kwargs)


def test_server_call_without_its_own_binding_cannot_borrow_old_approval(tmp_path):
    engine, executor, approvals, _ = make_engine(tmp_path)
    approvals.approve('run_shell', {'command': 'echo spare'}, cwd=str(tmp_path), env={})
    result, status = engine._execute_sync(ToolCall(id='spare', name='run_shell', arguments={'command': 'echo spare'}))
    assert status == 'error' and result['reason'] == 'no_approval'
    assert executor.calls == []


@pytest.mark.parametrize('mutation,reason', [
    ('command', 'command_changed'), ('cwd', 'cwd_changed'), ('env', 'env_changed'),
    ('executable', 'executable_changed'), ('expired', 'expired'), ('used', 'already_used'),
])
def test_bound_server_call_still_refuses_changed_identity(tmp_path, mutation, reason):
    from test_action_binding import _script
    engine, executor, approvals, _ = make_engine(tmp_path)
    script = _script(tmp_path / 'bin', 'kdna-probe', 'echo first')
    executor._env = {'PATH': str(script.parent)}
    call = ToolCall(id='unchanged-id', name='run_shell', arguments={'command': 'kdna-probe'})
    assert engine._mint_action_binding(call, engine._review_action(call), approved_by='test') is None
    binding = approvals.bindings[-1]
    if mutation == 'command':
        call.arguments['command'] += ' --changed'
    elif mutation == 'cwd':
        executor.cwd = str(tmp_path / 'other')
    elif mutation == 'env':
        executor._env['HOME'] = str(tmp_path / 'elsewhere')
    elif mutation == 'executable':
        script.write_text('#!/bin/sh\necho changed\n')
    elif mutation == 'expired':
        approvals.clock = lambda: binding.approved_at + 901
    else:
        approvals.verify('run_shell', call.arguments, binding=binding, cwd=executor.cwd, env=executor.environment())
    result, status = engine._execute_sync(call)
    assert status == 'error' and result['reason'] == reason
    assert executor.calls == [] and binding.consumed


@pytest.mark.parametrize('case', ['hard-floor', 'protected', 'isolation', 'background-start'])
def test_shell_runtime_refusals_never_finish_ok(tmp_path, case):
    from coworker.tools.executor_policy import IsolationUnavailable
    executor = _Recorder(tmp_path)
    registry = ToolRegistry()
    registry.register_all(shell_tools(executor, roots=[tmp_path]))
    command, background = 'echo sample', False
    if case == 'hard-floor':
        command = 'rm -rf /'
    elif case == 'protected':
        command = 'echo changed > .git/config'
    elif case == 'isolation':
        def unavailable(*args, **kwargs):
            raise IsolationUnavailable('test-only unavailable')
        executor.run = unavailable
    else:
        background = True
        executor.run_background = lambda _: {'error': 'failed to start background task'}
    with pytest.raises(ToolExecutionError) as exc:
        registry.execute('run_shell', {'command': command, 'run_in_background': background})
    assert exc.value.status == 'error' and executor.calls == []


def test_expired_runtime_retires_unconsumed_call_binding(tmp_path):
    engine, executor, approvals, _ = make_engine(tmp_path)
    call = ToolCall(id='x', name='run_shell', arguments={'command': 'echo guarded'})
    engine._mint_action_binding(call, engine._review_action(call), approved_by='test')
    def expired():
        raise RuntimeError('expired')
    engine.check_runtime = expired
    _, status = engine._execute_sync(call)
    assert status == 'denied' and executor.calls == [] and approvals.pending() == []
