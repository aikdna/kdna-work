"""Exact-action bindings survive only the explicit host-owned bounded transition.

Real shell closures and the production binding store are used; no model or service
is started. Pending Inbox/HTTP orchestration is covered by the host integration gate.
"""

from __future__ import annotations

from pathlib import Path
import shutil
import sys

import pytest

from coworker.bounded_work import (
    close_bounded_work, configure_bounded_work, mark_bounded_work_pending_action,
    transition_bounded_work_pending_snapshot,
)
from coworker.engine import TurnEngine
from coworker.hooks import HookRegistry
from coworker.permissions import ActionBindingError
from coworker.providers import ToolCall
from test_bounded_work_lifecycle import live_shell
from test_engine import ScriptedProvider


pytestmark = pytest.mark.skipif(
    sys.platform != "darwin" or not Path("/usr/bin/sandbox-exec").is_file(),
    reason="actual bounded shell requires the macOS isolation backend",
)


@pytest.fixture
def pending_engine(live_shell):
    base, root, contract = live_shell
    engine = TurnEngine(
        provider=ScriptedProvider([]), registry=base.registry, permissions=base.permissions,
        model="synthetic", instructions="synthetic bounded work", hook_registry=HookRegistry(),
    )
    engine.executor, engine.approvals = base.executor, base.approvals
    engine.audit_context = base.audit_context
    engine._interrupt_hooks = base._interrupt_hooks
    try:
        yield engine, root, contract
    finally:
        close_bounded_work(engine)


def _park_and_install(engine, contract, call, *, mark=True, configure_env=None):
    """Host captures the live prompt's old context, then installs and marks its grant."""
    old = engine.executor
    cwd, env = old.binding_cwd(), old.environment()
    reviewed = engine._review_action(call)
    configure_bounded_work(engine, contract)
    if configure_env is not None:
        configure_env(engine.executor)
    if mark:
        assert mark_bounded_work_pending_action(
            engine, prompt_id="actual-pending-prompt", tool_call_id=call.id,
            tool_name=call.name, arguments=call.arguments,
            previous_executor=old, previous_cwd=cwd, previous_env=env,
        )
    return reviewed, old


def test_exact_pending_action_executes_in_the_new_isolated_context(pending_engine):
    engine, root, contract = pending_engine
    call = ToolCall(id="first", name="run_shell", arguments={"command": "touch out/first.txt"})
    reviewed, old = _park_and_install(engine, contract, call)
    transformed = transition_bounded_work_pending_snapshot(engine, call, reviewed, approved_by="user")
    assert transformed is not reviewed
    assert transformed.cwd == reviewed.cwd and transformed.argv == reviewed.argv
    assert transformed.exe_path == reviewed.exe_path and transformed.exe_sha256 == reviewed.exe_sha256
    assert transformed.env_fingerprint != reviewed.env_fingerprint
    assert engine._mint_action_binding(call, transformed, approved_by="user") is None
    result, status = engine._execute_sync(call)
    assert status == "ok" and result["exit_code"] == 0
    assert (root / "out" / "first.txt").is_file()
    assert engine.executor is not old and engine.executor._inner is not None
    assert engine.approvals.bindings[-1].consumed
    # One grant cannot rebase another binding, even for the same provider call id.
    assert transition_bounded_work_pending_snapshot(engine, call, reviewed, approved_by="user") is reviewed
    assert mark_bounded_work_pending_action(
        engine, prompt_id="replacement", tool_call_id=call.id, tool_name=call.name,
        arguments=call.arguments, previous_executor=old,
        previous_cwd=old.binding_cwd(), previous_env=old.environment(),
    ) is False


def test_one_host_marker_can_only_transition_once_under_concurrent_calls(pending_engine):
    from concurrent.futures import ThreadPoolExecutor

    engine, _root, contract = pending_engine
    call = ToolCall(id="first", name="run_shell", arguments={"command": "cat src/a.txt"})
    reviewed, _old = _park_and_install(engine, contract, call)
    def transition(_):
        return transition_bounded_work_pending_snapshot(engine, call, reviewed, approved_by="user")
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(transition, range(8)))
    assert sum(result is not reviewed for result in results) == 1
    assert engine.approvals.bindings == [] and engine.executor._inner is None


@pytest.mark.parametrize("case", ["no-marker", "policy", "different-call", "script", "outbound", "background"])
def test_other_approvals_keep_their_pre_prompt_snapshot(pending_engine, case):
    engine, _root, contract = pending_engine
    arguments = {"command": "touch out/first.txt"}
    if case == "script":
        arguments = {"command": "sh -c 'touch out/first.txt'"}
    elif case == "outbound":
        arguments = {"command": "curl https://example.com"}
    elif case == "background":
        arguments = {"command": "sleep 30", "run_in_background": True}
    call = ToolCall(id="first", name="run_shell", arguments=arguments)
    reviewed, _old = _park_and_install(engine, contract, call, mark=case != "no-marker")
    if case == "different-call":
        call = ToolCall(id="other", name="run_shell", arguments=arguments)
    by = "policy: bounded-work" if case == "policy" else "user"
    transformed = transition_bounded_work_pending_snapshot(engine, call, reviewed, approved_by=by)
    assert transformed is reviewed
    # The narrow bridge does not remove the existing env_changed execution refusal.
    assert engine._mint_action_binding(call, transformed, approved_by=by) is None
    result, status = engine._execute_sync(call)
    assert status == "error" and result["reason"] == "env_changed"
    assert engine.executor._inner is None  # including outbound: no process/network started


@pytest.mark.parametrize("mutation", ["arguments", "old-env", "new-env", "new-cwd", "executable"])
def test_pending_transition_refuses_identity_changes_before_minting(pending_engine, mutation):
    engine, root, contract = pending_engine
    call = ToolCall(id="first", name="run_shell", arguments={"command": "cat src/a.txt"})
    configure_env = None
    executable = None
    if mutation == "executable":
        # The exact same known primitive resolves in both contexts; only its bytes change.
        bin_dir = root / "bin"
        bin_dir.mkdir()
        executable = bin_dir / "cat"
        shutil.copyfile("/bin/cat", executable)
        executable.chmod(0o700)
        path = f"{bin_dir}:/usr/bin:/bin:/usr/sbin:/sbin"
        engine.executor._env["PATH"] = path
        configure_env = lambda executor: executor._env.update({"PATH": path})
    reviewed, old = _park_and_install(engine, contract, call, configure_env=configure_env)
    if mutation == "arguments":
        call.arguments["command"] = "touch out/changed.txt"
    elif mutation == "old-env":
        old._env["HOME"] = str(root / "elsewhere")
    elif mutation == "new-env":
        engine.executor._env["HOME"] = str(root / "elsewhere")
    elif mutation == "new-cwd":
        engine.executor.cwd = str(root / "out")
    else:
        executable.write_bytes(b"changed executable bytes\n")
    with pytest.raises(ActionBindingError):
        transition_bounded_work_pending_snapshot(engine, call, reviewed, approved_by="user")
    assert engine.approvals.bindings == []
    assert engine.executor._inner is None and not (root / "out" / "changed.txt").exists()


@pytest.mark.parametrize("mutation", ["revoke", "expire", "attempt", "executor", "resolver"])
def test_retired_or_replaced_authority_cannot_transition_a_pending_call(pending_engine, mutation):
    engine, _root, contract = pending_engine
    call = ToolCall(id="first", name="run_shell", arguments={"command": "cat src/a.txt"})
    reviewed, old = _park_and_install(engine, contract, call)
    install = engine._bounded_work_install
    if mutation == "revoke":
        close_bounded_work(engine)
    elif mutation == "expire":
        install.authority._clock = lambda: contract.expires_at + 1
    elif mutation == "attempt":
        engine.permissions.begin_task_scope()
    elif mutation == "executor":
        engine.executor = old
    else:
        engine.permissions.work_contract_resolver = lambda *_: None
    assert transition_bounded_work_pending_snapshot(engine, call, reviewed, approved_by="user") is reviewed
    assert engine.approvals.bindings == []
