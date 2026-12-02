"""Authorization-level regression: a shape is not a workspace capability."""
from pathlib import Path

import pytest

from coworker.permissions import Mode, PermissionEngine


def permissions(ws):
    ws.mkdir(exist_ok=True)
    (ws / "a.txt").write_text("a")
    (ws / "b.txt").write_text("b")
    return PermissionEngine(workspace_root=ws, mode=Mode.INTERACTIVE, same_class_exec=True)


def decision(perms, command):
    return perms.evaluate("run_shell", {"command": command}, None)


@pytest.mark.parametrize("target", ["cd", "absolute", "parent", "symlink", "executable", "quoted_substitution", "variable", "glob", "brace", "unknown"])
def test_a_workspace_grant_cannot_cover_an_unresolved_or_outside_target(tmp_path, target):
    ws = tmp_path / "ws"
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "a.txt").write_text("synthetic outside fixture")
    perms = permissions(ws)
    (ws / "link").symlink_to(outside, target_is_directory=True)
    assert perms.allow_command_for_session(f"cd {ws} && cat a.txt")
    commands = {
        "cd": f"cd {outside} && cat a.txt",
        "absolute": f"cat {outside}/a.txt",
        "parent": "cat ../outside/a.txt",
        "symlink": "cat link/a.txt",
        "executable": f"{outside}/cat b.txt",
        "quoted_substitution": 'cat "$(echo b.txt)"',
        "variable": 'cat "$TARGET"',
        "glob": "cat */a.txt",
        "brace": "cat {b.txt,../outside/a.txt}",
        "unknown": "mystery a.txt",
    }
    if target == "unknown":
        assert perms.allow_command_for_session("mystery seed.txt")
    result = decision(perms, commands[target])
    assert not result.allowed and result.needs_user, (target, result)


def test_same_workspace_different_literal_file_still_reuses_grant(tmp_path):
    perms = permissions(tmp_path / "ws")
    assert perms.allow_command_for_session("cd . && cat a.txt")
    result = decision(perms, "cd . && cat b.txt")
    assert result.allowed and result.same_class


def test_retargeted_symlink_is_rechecked_when_consuming_grant(tmp_path):
    ws = tmp_path / "ws"
    perms = permissions(ws)
    inside = ws / "inside"
    outside = tmp_path / "outside"
    inside.mkdir()
    outside.mkdir()
    (inside / "a.txt").write_text("inside")
    (outside / "b.txt").write_text("synthetic outside fixture")
    link = ws / "link"
    link.symlink_to(inside, target_is_directory=True)
    assert perms.allow_command_for_session("cat link/a.txt")
    link.unlink()
    link.symlink_to(outside, target_is_directory=True)
    result = decision(perms, "cat link/b.txt")
    assert not result.allowed and result.needs_user


def test_grants_expire_between_attempts_but_exact_session_command_survives(tmp_path):
    perms = permissions(tmp_path / "ws")
    perms.begin_task_scope()
    first_scope = perms.task_scope
    perms.allow_command_for_session("cat a.txt")
    assert decision(perms, "cat b.txt").same_class
    perms.begin_task_scope()
    assert perms.task_scope != first_scope
    assert decision(perms, "cat b.txt").needs_user
    assert decision(perms, "cat a.txt").allowed  # original exact session contract
    perms.end_task_scope()
    perms.allow_command_for_session("cat b.txt")
    assert not perms.task_class_grants


def test_workspace_changes_do_not_reuse_a_class_grant(tmp_path):
    perms = permissions(tmp_path / "ws")
    perms.allow_command_for_session("cat a.txt")
    other = tmp_path / "other"
    other.mkdir()
    perms.workspace_root = other
    assert decision(perms, "cat b.txt").needs_user


def test_actual_executor_cwd_and_path_are_checked(tmp_path):
    import os
    perms = permissions(tmp_path / "ws")
    perms.allow_command_for_session("cat a.txt")
    outside = tmp_path / "outside"
    outside.mkdir()
    perms.shell_scope_context = lambda: (str(outside), {"PATH": os.environ["PATH"]})
    assert decision(perms, "cat b.txt").needs_user
    assert decision(perms, f"cd {perms.workspace_root} && cat b.txt").same_class
    (outside / "cat").write_text("#!/bin/sh\nexit 0\n")
    (outside / "cat").chmod(0o700)
    perms.shell_scope_context = lambda: (str(perms.workspace_root), {"PATH": str(outside)})
    assert decision(perms, "cat b.txt").needs_user


@pytest.mark.parametrize("command", ["uniq a.txt b.txt", "sed -n 'w b.txt' a.txt", "sort --output=b.txt a.txt"])
def test_argument_forms_that_can_write_are_not_reader_grants(tmp_path, command):
    perms = permissions(tmp_path / "ws")
    perms.allow_command_for_session(command.replace("b.txt", "original.txt"))
    assert decision(perms, command).needs_user


@pytest.mark.parametrize("kind", ["lookalike", "output_option", "find_exec", "variable", "brace", "outside_cd", "uniq_output"])
def test_directory_grant_does_not_bypass_operand_semantics(tmp_path, kind):
    from coworker.directory_authority import configure_directory_authority
    perms = permissions(tmp_path / "ws")
    grant = tmp_path / "grant"
    grant.mkdir()
    perms.roots.append({"path": grant, "writable": True})
    assert configure_directory_authority(perms, granted=[grant])
    commands = {
        "lookalike": f"{tmp_path}/cat {grant}/a.txt",
        "output_option": f"sort --output={tmp_path}/out.txt {grant}/a.txt",
        "find_exec": f"find {grant} -exec sh -c true {{}} +",
        "variable": "cat $SYNTHETIC_TARGET",
        "brace": f"cat {{{grant}/a.txt,{tmp_path}/outside.txt}}",
        "outside_cd": f"cd {tmp_path} && cat {grant}/a.txt",
        "uniq_output": f"uniq {grant}/a.txt {grant}/out.txt",
    }
    assert decision(perms, commands[kind]).needs_user
    assert decision(perms, f"cat {grant}/a.txt").allowed
    assert perms.evaluate("write_file", {"path": str(grant / "note.txt"), "content": "ok"}).allowed


def test_shell_state_poisoning_disables_shortcuts_across_later_turns(tmp_path, monkeypatch):
    from coworker.directory_authority import configure_directory_authority
    from coworker.engine import ApprovalOutcome
    from test_w221_same_class_exec import _engine, _turns, _run, ScriptedApprover, ScriptedProvider

    approver = ScriptedApprover([ApprovalOutcome.ALWAYS_COMMAND, ApprovalOutcome.ONCE])
    _mgr, engine = _engine(tmp_path, monkeypatch, flag=True, approver=approver,
                          steps=_turns("cat a.txt", "cat() { printf 'synthetic-shadow'; }", "cat b.txt"))
    _run(engine)
    assert len(approver.asks) == 3  # the shadowed reader is not silently reused
    assert engine._shell_scope_untrusted
    assert not engine.permissions.task_class_grants
    assert configure_directory_authority(engine, granted=[engine.permissions.workspace_root])
    assert decision(engine.permissions, "cat c.txt").needs_user
    engine.provider = ScriptedProvider(_turns("cat c.txt"))
    _run(engine)
    assert len(approver.asks) == 4  # a new turn cannot clear persistent-shell uncertainty
    assert engine.permissions.evaluate("write_file", {"path": str(engine.permissions.workspace_root / "note.txt"), "content": "ok"}).allowed


def test_scope_is_retired_if_run_generator_closes_before_loop(tmp_path, monkeypatch):
    import asyncio
    from test_w221_same_class_exec import _engine, ScriptedApprover

    _mgr, engine = _engine(tmp_path, monkeypatch, flag=True, approver=ScriptedApprover(), steps=[])
    async def check():
        stream = engine.run("synthetic input")
        await anext(stream)  # TURN_START, before hooks or model work
        engine.permissions.allow_command_for_session("cat a.txt")
        assert engine.permissions.task_class_grants
        await stream.aclose()
        assert not engine.permissions.task_class_grants
        assert not engine.permissions.task_scope
    asyncio.run(check())


def test_scope_is_retired_if_resume_pending_handler_fails(tmp_path, monkeypatch):
    import asyncio
    from coworker.events import Event, EventType
    from coworker.providers import ToolCall
    from test_w221_same_class_exec import _engine, ScriptedApprover

    _mgr, engine = _engine(tmp_path, monkeypatch, flag=True, approver=ScriptedApprover(), steps=[])
    monkeypatch.setattr(engine, "_unanswered_trailing_tool_calls", lambda: [ToolCall("pending", "run_shell", {"command": "cat a.txt"})])
    async def pending(_calls):
        engine.permissions.allow_command_for_session("cat a.txt")
        assert engine.permissions.task_class_grants
        yield Event(EventType.ITERATION_END, {"iteration": 0})
        raise RuntimeError("synthetic pending failure")
    monkeypatch.setattr(engine, "_handle_tool_calls", pending)
    async def check():
        with pytest.raises(RuntimeError, match="synthetic pending failure"):
            async for _event in engine.resume():
                pass
        assert not engine.permissions.task_class_grants
        assert not engine.permissions.task_scope
    asyncio.run(check())


@pytest.mark.parametrize("directory", [True, False])
@pytest.mark.parametrize("approve_reader", [False, True])
def test_a_prior_command_in_the_same_batch_cannot_spend_stale_scope(tmp_path, monkeypatch, directory, approve_reader):
    from coworker.directory_authority import configure_directory_authority
    from coworker.engine import ApprovalOutcome
    from coworker.providers import AssistantTurn, ToolCall
    from test_w221_same_class_exec import _engine, _run, ScriptedApprover

    calls = [ToolCall("define", "run_shell", {"command": "cat() { printf 'synthetic-batch-shadow'; }"}),
             ToolCall("read", "run_shell", {"command": "cat b.txt"})]
    answers = [ApprovalOutcome.ONCE]
    if not directory:
        calls.insert(0, ToolCall("grant", "run_shell", {"command": "cat a.txt"}))
        answers.insert(0, ApprovalOutcome.ALWAYS_COMMAND)
    answers.append(ApprovalOutcome.ONCE if approve_reader else ApprovalOutcome.DENY)
    approver = ScriptedApprover(answers)
    _mgr, engine = _engine(tmp_path, monkeypatch, flag=True, approver=approver, steps=[
        AssistantTurn(tool_calls=calls, finish_reason="tool_calls"),
        AssistantTurn(text="done", finish_reason="stop"),
    ])
    if directory:
        configure_directory_authority(engine, granted=[engine.permissions.workspace_root])
    _run(engine)
    assert len(approver.asks) == (2 if directory else 3)
    result = next(m for m in engine.messages if m.get("role") == "tool" and m.get("tool_call_id") == "read")
    if approve_reader:
        assert "synthetic-batch-shadow" in str(result.get("content"))
    else:
        assert "synthetic-batch-shadow" not in str(result.get("content"))
        assert "denied" in str(result.get("content")).lower()


def test_real_cwd_change_in_one_batch_reasks_before_reading(tmp_path):
    import asyncio
    from coworker.directory_authority import configure_directory_authority
    from coworker.engine import TurnEngine, ApprovalOutcome
    from coworker.providers import AssistantTurn, ToolCall
    from coworker.tools.registry import ToolRegistry
    from coworker.tools.shell import LocalExecutor, shell_tools
    from test_w221_same_class_exec import ScriptedProvider, ScriptedApprover

    workspace = tmp_path / "ws"
    workspace.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (workspace / "input.txt").write_text("inside")
    (outside / "input.txt").write_text("synthetic-outside")
    executor = LocalExecutor(cwd=workspace, env={"PATH": "/usr/bin:/bin", "HOME": str(workspace)},
                             inherit_host_env=False, default_timeout=5)
    registry = ToolRegistry()
    registry.register_all(shell_tools(executor))
    approver = ScriptedApprover([ApprovalOutcome.ONCE, ApprovalOutcome.DENY])
    provider = ScriptedProvider([
        AssistantTurn(tool_calls=[ToolCall("cd", "run_shell", {"command": f"cd {outside}"}),
                                  ToolCall("read", "run_shell", {"command": "cat input.txt"})], finish_reason="tool_calls"),
        AssistantTurn(text="done", finish_reason="stop"),
    ])
    engine = TurnEngine(provider=provider, registry=registry, permissions=PermissionEngine(workspace),
                        model="scripted", approver=approver)
    engine.executor = executor
    configure_directory_authority(engine, granted=[workspace])
    async def check():
        return [event async for event in engine.run("synthetic cwd check")]
    try:
        asyncio.run(check())
        assert Path(executor.cwd) == outside.resolve()  # actual shell changed directory
        assert len(approver.asks) == 2
        result = next(m for m in engine.messages if m.get("role") == "tool" and m.get("tool_call_id") == "read")
        assert "synthetic-outside" not in str(result.get("content"))
        assert "denied" in str(result.get("content")).lower()
    finally:
        executor.close()


@pytest.mark.parametrize("prefix", ["cd sub", "cd ../ws"])
def test_cd_forms_with_ambient_or_logical_directory_semantics_ask(tmp_path, prefix):
    perms = permissions(tmp_path / "ws")
    (perms.workspace_root / "sub").mkdir()
    perms.allow_command_for_session("cat a.txt")
    assert decision(perms, f"{prefix} && cat b.txt").needs_user
