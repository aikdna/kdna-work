"""Exercise real shell closures across a bounded attempt, without a model or server."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
import sys
import time
from types import SimpleNamespace

import pytest

from coworker.bounded_work import build_contract, close_bounded_work, configure_bounded_work
from coworker.permissions import ActionApprovalStore, PermissionEngine, current_action_approval
from coworker.recovery import RecoveryStore
from coworker.tools.project_executor import ProjectExecutor
from coworker.tools.registry import ToolExecutionError, ToolRegistry
from coworker.tools.shell import LocalExecutor, shell_tools


pytestmark = pytest.mark.skipif(
    sys.platform != "darwin" or not Path("/usr/bin/sandbox-exec").is_file(),
    reason="actual bounded shell requires the macOS isolation backend",
)


@pytest.fixture
def live_shell(tmp_path):
    root = tmp_path / "work"
    (root / "src").mkdir(parents=True)
    (root / "out").mkdir()
    (root / "src" / "a.txt").write_text("source\n")
    original = LocalExecutor(
        cwd=root, inherit_host_env=False,
        env={"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "HOME": str(tmp_path),
             "TMPDIR": str(tmp_path)}, default_timeout=5,
    )
    permissions = PermissionEngine(root)
    permissions.begin_task_scope()
    approvals = ActionApprovalStore()
    recovery = RecoveryStore(tmp_path / "recovery").for_session("bounded-lifecycle")
    registry = ToolRegistry()
    registry.register_all(shell_tools(original, approvals=approvals, recovery=recovery,
                                      roots=permissions.roots,
                                      session_id="bounded-lifecycle"))
    engine = SimpleNamespace(
        executor=original, permissions=permissions, approvals=approvals, registry=registry,
        recovery=recovery,
        audit_context={"session_id": "bounded-lifecycle"},
        _interrupt_hooks=[original.interrupt_now],
    )
    contract = build_contract(
        project_id="p", member_id="m", task_id="t", root=root,
        read_only_roots=[root / "src"], writable_roots=[root / "out"],
        action_classes=["read", "write", "check"], issued_by="user",
    )
    try:
        yield engine, root, contract
    finally:
        close_bounded_work(engine)
        for task_id in list(original._bg_tasks):
            original.background_kill(task_id)
        proc = original._proc
        original.close()
        proc.wait(timeout=3)


def _approved(engine, command, *, executor=None, fn=None, background=False):
    """Use the production exact-action binding and registry closure, not executor.run."""
    executor = executor or engine.executor
    arguments = {"command": command, "run_in_background": background}
    binding = engine.approvals.approve(
        "run_shell", arguments, cwd=executor.binding_cwd(), env=executor.environment(),
        approved_by="user",
    )
    token = current_action_approval.set((engine.approvals, binding))
    try:
        if fn is not None:
            return fn(**arguments)
        return engine.registry.execute("run_shell", arguments)
    finally:
        current_action_approval.reset(token)


@pytest.mark.parametrize("reason", ["user_revoked", "attempt_closed"])
def test_cached_engine_shell_runs_after_close_with_a_new_user_approval(live_shell, reason):
    engine, root, contract = live_shell
    assert _approved(engine, "cat src/a.txt")["output"].strip() == "source"
    originals = {name: engine.registry.get(name) for name in engine.registry.names()}
    configure_bounded_work(engine, contract)
    bounded = engine.executor
    stale = engine.registry.get("run_shell").func
    assert _approved(engine, "cat src/a.txt")["output"].strip() == "source"

    assert close_bounded_work(engine, reason=reason)
    engine.permissions.end_task_scope()
    engine.permissions.begin_task_scope()
    assert engine.permissions.evaluate("run_shell", {"command": "touch out/next.txt"}).needs_user
    token = current_action_approval.set((engine.approvals, None))
    try:
        with pytest.raises(ToolExecutionError, match="no_approval"):
            engine.registry.execute("run_shell", {"command": "touch out/next.txt"})
    finally:
        current_action_approval.reset(token)
    assert not (root / "out" / "next.txt").exists()
    assert _approved(engine, "touch out/next.txt")["exit_code"] == 0
    assert (root / "out" / "next.txt").is_file()
    for name, old in originals.items():
        restored = engine.registry.get(name)
        assert restored is not old  # stale ToolSpec approvals do not become current again
        assert restored.func is old.func
        assert restored.schema == old.schema and restored.metadata is old.metadata
        assert restored.validator is old.validator
    refused = _approved(engine, "touch out/stale.txt", executor=bounded, fn=stale)
    assert refused.get("refused") and "revoked" in str(refused)
    assert not (root / "out" / "stale.txt").exists()
    assert close_bounded_work(engine) is False


def test_original_background_output_and_kill_closures_return_after_close(live_shell):
    engine, _root, contract = live_shell
    task = _approved(engine, "sleep 30", background=True)
    task_id = task["task_id"]
    original_task = engine.executor.background_task(task_id)
    configure_bounded_work(engine, contract)
    with pytest.raises(ToolExecutionError, match="project_background_requires_preview_tool"):
        _approved(engine, "sleep 30", background=True)
    assert close_bounded_work(engine)
    snapshot = engine.registry.execute("shell_task_output", {"task_id": task_id})
    assert snapshot["task_id"] == task_id and snapshot["status"] == "running"
    stopped = engine.registry.execute("shell_task_kill", {"task_id": task_id})
    assert stopped["task_id"] == task_id
    assert original_task is engine.executor.background_task(task_id)
    assert engine.registry.execute("shell_task_output", {"task_id": task_id})["status"] != "running"


def test_revocation_kills_bounded_shell_descendants_and_cannot_restore_old_authority(live_shell):
    engine, root, contract = live_shell
    configure_bounded_work(engine, contract)
    old_executor = engine.executor
    stale = engine.registry.get("run_shell").func
    assert _approved(engine, "(sleep 1; touch out/late.txt) >/dev/null 2>&1 & echo armed")["exit_code"] == 0
    assert close_bounded_work(engine, reason="user_revoked")
    # Reusing the cached engine for another approved work item must not revive the old closure.
    engine.permissions.end_task_scope()
    engine.permissions.begin_task_scope()
    configure_bounded_work(engine, contract)
    assert _approved(engine, "touch out/fresh.txt")["exit_code"] == 0
    refused = _approved(engine, "touch out/revived.txt", executor=old_executor, fn=stale)
    assert refused.get("refused")
    time.sleep(1.2)
    assert (root / "out" / "fresh.txt").is_file()
    assert not (root / "out" / "revived.txt").exists()
    assert not (root / "out" / "late.txt").exists()


def test_rebinding_preserves_tool_contract_and_does_not_overwrite_new_host_tools(live_shell):
    engine, _root, contract = live_shell
    old = engine.registry.get("run_shell")
    old.schema["function"]["description"] = "host-specific shell contract"
    marker = object()
    old.metadata = marker
    configure_bounded_work(engine, contract)
    bounded = engine.registry.get("run_shell")
    assert bounded.schema == old.schema and bounded.metadata is marker
    assert bounded.validator is old.validator
    # A later host registration is authoritative; close only owns its own installed specs.
    newer = replace(bounded, func=old.func)
    engine.registry._tools["run_shell"] = newer
    assert close_bounded_work(engine)
    assert engine.registry.get("run_shell") is newer
    assert _approved(engine, "cat src/a.txt")["output"].strip() == "source"


def test_restored_shell_keeps_the_original_recovery_store(live_shell):
    engine, root, contract = live_shell
    victim = root / "out" / "restore-me.txt"
    victim.write_text("keep these bytes\n")
    configure_bounded_work(engine, contract)
    assert close_bounded_work(engine)
    deleted = _approved(engine, "rm out/restore-me.txt")
    assert deleted["recoverable"] is True and not victim.exists()
    entries = engine.recovery.list_trash()
    assert len(entries) == 1
    assert engine.recovery.restore(entries[0]["id"])["ok"] is True
    assert victim.read_text() == "keep these bytes\n"


def test_expired_shell_closure_stays_invalid_after_a_new_attempt(live_shell):
    engine, root, contract = live_shell
    now = [contract.issued_at]
    configure_bounded_work(engine, contract, clock=lambda: now[0])
    stale = engine.registry.get("run_shell").func
    expired_executor = engine.executor
    assert _approved(engine, "cat src/a.txt")["output"].strip() == "source"
    now[0] = contract.expires_at + 1
    assert engine.permissions.evaluate("run_shell", {"command": "touch out/expired.txt"}).needs_user
    refused = _approved(engine, "touch out/expired.txt", executor=expired_executor, fn=stale)
    assert refused.get("refused") and "revoked" in str(refused)
    assert close_bounded_work(engine, reason="expired")
    engine.permissions.end_task_scope()
    engine.permissions.begin_task_scope()
    now[0] = contract.issued_at  # even a clock reversal cannot reopen a retired executor
    configure_bounded_work(engine, contract, clock=lambda: now[0])
    assert _approved(engine, "touch out/current.txt")["exit_code"] == 0
    refused = _approved(engine, "touch out/expired.txt", executor=expired_executor, fn=stale)
    assert refused.get("refused")
    assert not (root / "out" / "expired.txt").exists()


def test_approved_delete_during_contract_keeps_the_actual_session_recovery_hook(live_shell):
    engine, root, contract = live_shell
    original_store = engine.recovery
    # The registered closure's session hook is authoritative even if an unrelated
    # engine attribute was later pointed at a different store.
    engine.recovery = RecoveryStore(root.parent / "unrelated-recovery")
    victim = root / "out" / "recover-during-contract.txt"
    victim.write_text("keep these bytes\n")
    configure_bounded_work(engine, contract)
    assert engine.permissions.evaluate("run_shell", {"command": "rm out/recover-during-contract.txt"}).needs_user
    deleted = _approved(engine, "rm out/recover-during-contract.txt")
    assert deleted["exit_code"] == 0 and deleted["recoverable"] is True
    assert len(deleted["trash_ids"]) == 1 and not victim.exists()
    assert engine.recovery.list_trash() == []
    entries = original_store.list_trash()
    assert len(entries) == 1 and entries[0]["src"] == str(victim)
    assert Path(entries[0]["dst"]).read_text() == "keep these bytes\n"
    assert original_store.restore(entries[0]["id"])["ok"] is True
    assert victim.read_text() == "keep these bytes\n"
    assert engine.executor._inner is None  # the exact approved recovery route did the move


@pytest.mark.parametrize("retirement", ["revoke", "close", "expire", "attempt"])
def test_retired_bounded_closure_cannot_trash_with_a_new_action_token(live_shell, retirement):
    engine, root, contract = live_shell
    victim = root / "out" / "keep.txt"
    victim.write_text("untouched\n")
    configure_bounded_work(engine, contract)
    bounded = engine.executor
    stale = engine.registry.get("run_shell").func
    if retirement == "revoke":
        close_bounded_work(engine, reason="user_revoked")
    elif retirement == "close":
        bounded.close()
    elif retirement == "expire":
        engine._bounded_work_install.authority._clock = lambda: contract.expires_at + 1
    else:
        engine.permissions.begin_task_scope()
    refused = _approved(engine, "rm out/keep.txt", executor=bounded, fn=stale)
    assert refused.get("error") and refused.get("exit_code") != 0
    assert victim.read_text() == "untouched\n" and engine.recovery.list_trash() == []
    assert bounded._inner is None


@pytest.mark.parametrize("target", ["readonly", "ungranted", "symlink", "protected-child", "directory-limit"])
def test_bounded_host_trash_cannot_bypass_the_write_boundary(live_shell, monkeypatch, target):
    engine, root, contract = live_shell
    if target == "readonly":
        victim, command = root / "src" / "a.txt", "rm src/a.txt"
    elif target == "ungranted":
        victim = root / "private.txt"
        victim.write_text("outside writable roots\n")
        command = "rm private.txt"
    elif target == "symlink":
        (root / "out" / "alias").symlink_to(root / "src", target_is_directory=True)
        victim, command = root / "src" / "a.txt", "rm out/alias/a.txt"
    elif target == "protected-child":
        victim = root / "out" / "bundle" / ".git" / "config"
        victim.parent.mkdir(parents=True)
        victim.write_text("protected bytes\n")
        command = "rm -r out/bundle"
    else:
        from coworker import bounded_work
        monkeypatch.setattr(bounded_work, "_RECOVERY_DIRECTORY_ENTRY_LIMIT", 1)
        victim = root / "out" / "bundle" / "first.txt"
        victim.parent.mkdir()
        victim.write_text("first bytes\n")
        (victim.parent / "second.txt").write_text("second bytes\n")
        command = "rm -r out/bundle"
    before = victim.read_bytes()
    configure_bounded_work(engine, contract)
    with pytest.raises(ToolExecutionError, match="recoverable delete failed"):
        _approved(engine, command)
    assert victim.read_bytes() == before and engine.recovery.list_trash() == []
    assert engine.executor._inner is None


def test_every_target_checks_revocation_before_its_own_trash_move(live_shell, monkeypatch):
    engine, root, contract = live_shell
    first, second = root / "out" / "first.txt", root / "out" / "second.txt"
    first.write_text("first\n")
    second.write_text("second\n")
    original_trash = engine.recovery.trash
    configure_bounded_work(engine, contract)
    authority = engine._bounded_work_install.authority
    def trash_then_revoke(path, *, reason=""):
        entry = original_trash(path, reason=reason)
        authority.revoke("revoked_between_targets")
        return entry
    monkeypatch.setattr(engine.recovery, "trash", trash_then_revoke)
    with pytest.raises(ToolExecutionError, match="recoverable delete failed"):
        _approved(engine, "rm out/first.txt out/second.txt")
    assert not first.exists() and second.read_text() == "second\n"
    entries = engine.recovery.list_trash()
    assert len(entries) == 1 and Path(entries[0]["dst"]).read_text() == "first\n"


def test_revoke_waits_for_an_already_admitted_trash_move(live_shell, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor, TimeoutError
    import threading

    engine, root, contract = live_shell
    victim = root / "out" / "first.txt"
    victim.write_text("first\n")
    original_trash = engine.recovery.trash
    entered, release, revoking = threading.Event(), threading.Event(), threading.Event()
    def paused_trash(path, *, reason=""):
        entered.set()
        assert release.wait(timeout=3)
        return original_trash(path, reason=reason)
    monkeypatch.setattr(engine.recovery, "trash", paused_trash)
    configure_bounded_work(engine, contract)
    def revoke():
        revoking.set()
        return close_bounded_work(engine, reason="user_revoked")
    with ThreadPoolExecutor(max_workers=2) as pool:
        deleting = pool.submit(_approved, engine, "rm out/first.txt")
        try:
            assert entered.wait(timeout=3)
            revoked = pool.submit(revoke)
            assert revoking.wait(timeout=3)
            with pytest.raises(TimeoutError):
                revoked.result(timeout=.05)
        finally:
            release.set()
        assert deleting.result(timeout=3)["recoverable"] is True
        assert revoked.result(timeout=3) is True
    entries = engine.recovery.list_trash()
    assert len(entries) == 1 and Path(entries[0]["dst"]).read_text() == "first\n"
