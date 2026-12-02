"""Phase 0 - approval-to-action binding with a pre-execution re-check (plan section 4.5).

An approval binds the action identity (tool, command text, argv, cwd, exec-relevant
env, executable real path + content hash). Immediately before execution the same
identity is recomputed and compared, so a command edited after approval - or an
executable swapped for another file at the same path - is refused instead of run.
"""

from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest

from coworker.tools.shell import Executor, LocalExecutor, shell_tools


def _api():
    from coworker import permissions

    assert hasattr(permissions, "ActionSnapshot"), (
        "action-binding API missing (RED before the Phase 0 implementation)"
    )
    return permissions


def _script(directory: Path, name: str, body: str) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / name
    path.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


class _Recorder(Executor):
    """Stands in for a real executor: records commands, exposes the session cwd/env."""

    def __init__(self, cwd: Path, env: dict[str, str] | None = None) -> None:
        self.cwd = str(cwd)
        self._env = dict(env or {})
        self.calls: list[str] = []

    def environment(self) -> dict[str, str]:
        return dict(self._env)

    def run(self, command: str, timeout=None):  # type: ignore[override]
        self.calls.append(command)
        return {"command": command, "exit_code": 0, "output": "", "timed_out": False}

    def run_background(self, command: str):  # type: ignore[override]
        self.calls.append(command)
        return {"task_id": "bg-1", "status": "running"}


def test_snapshot_binds_the_action_identity(tmp_path):
    api = _api()
    bin_dir = tmp_path / "bin"
    _script(bin_dir, "kdna-probe", "echo probe")
    env = {"PATH": str(bin_dir), "HOME": str(tmp_path), "ANTHROPIC_API_KEY": "x"}

    snap = api.ActionSnapshot.capture(
        "run_shell", "kdna-probe --now", cwd=str(tmp_path), env=env
    )
    assert snap.command == "kdna-probe --now"
    assert snap.argv == ("kdna-probe", "--now")
    assert snap.cwd == str(tmp_path)
    assert snap.exe_path == str((bin_dir / "kdna-probe").resolve())
    assert snap.exe_sha256 and len(snap.exe_sha256) == 64
    assert snap.content_sha256 and len(snap.content_sha256) == 64
    # Credentials are never part of the binding, not even as a fingerprint input.
    assert "ANTHROPIC_API_KEY" not in dict(snap.env)
    assert "ANTHROPIC_API_KEY" not in snap.to_dict()["env"]
    # The binding is content-addressed over the whole identity.
    other = api.ActionSnapshot.capture(
        "run_shell", "kdna-probe --now", cwd=str(tmp_path / "sub"), env=env
    )
    assert other.content_sha256 != snap.content_sha256


def test_identical_action_reproduces_the_same_hash(tmp_path):
    api = _api()
    env = {"PATH": os.environ.get("PATH", ""), "HOME": str(tmp_path)}
    one = api.ActionSnapshot.capture("run_shell", "echo hi", cwd=str(tmp_path), env=env)
    two = api.ActionSnapshot.capture("run_shell", "echo hi", cwd=str(tmp_path), env=env)
    assert one.content_sha256 == two.content_sha256


def test_nonexec_token_binds_content_even_without_an_executable(tmp_path):
    api = _api()
    # A shell builtin has no executable on PATH; the command text is still bound (macOS
    # ships /usr/bin/cd, so use a token that is genuinely a builtin).
    snap = api.ActionSnapshot.capture("run_shell", "export KDNA_PROBE=1", cwd=str(tmp_path), env={})
    assert snap.exe_path is None and snap.exe_sha256 is None
    changed = api.ActionSnapshot.capture(
        "run_shell", "export KDNA_PROBE=2", cwd=str(tmp_path), env={}
    )
    assert changed.content_sha256 != snap.content_sha256


def test_approved_action_runs_and_a_changed_command_is_refused(tmp_path):
    api = _api()
    rec = _Recorder(tmp_path)
    store = api.ActionApprovalStore()
    tools = {tool.__name__: tool for tool in shell_tools(rec, approvals=store)}
    env = rec.environment()

    approved = store.approve("run_shell", {"command": "echo one"}, cwd=str(tmp_path), env=env)
    first = tools["run_shell"](command="echo one")
    assert first.get("refused") is not True, first
    assert rec.calls == ["echo one"]

    # One character changed after approval -> the re-check must refuse.
    refused = tools["run_shell"](command="echo two")
    assert refused.get("refused") is True, refused
    assert refused.get("reason") == "command_changed"
    assert rec.calls == ["echo one"], "the changed command must not reach the executor"
    assert refused.get("approval") == approved.token


def test_unapproved_action_is_refused_before_execution(tmp_path):
    api = _api()
    rec = _Recorder(tmp_path)
    store = api.ActionApprovalStore()
    tools = {tool.__name__: tool for tool in shell_tools(rec, approvals=store)}
    result = tools["run_shell"](command="echo unapproved")
    assert result.get("refused") is True
    assert result.get("reason") in {"no_approval", "unapproved"}
    assert rec.calls == []


def test_executable_swapped_at_the_same_path_is_refused(tmp_path):
    api = _api()
    bin_dir = tmp_path / "bin"
    tool = _script(bin_dir, "kdna-probe", "echo first")
    store = api.ActionApprovalStore()
    env = {"PATH": f"{bin_dir}:{os.environ.get('PATH', '')}", "HOME": str(tmp_path)}
    rec = _Recorder(tmp_path, env=env)

    store.approve("run_shell", {"command": "kdna-probe"}, cwd=str(tmp_path), env=env)
    # Same path, different bytes (a swapped binary/script) -> executed content differs.
    tool.write_text("#!/bin/sh\necho second\n", encoding="utf-8")

    tools = {fn.__name__: fn for fn in shell_tools(rec, approvals=store)}
    result = tools["run_shell"](command="kdna-probe")
    assert result.get("refused") is True, result
    assert result.get("reason") == "executable_changed"
    assert rec.calls == []


def test_cwd_change_after_approval_is_refused(tmp_path):
    api = _api()
    rec = _Recorder(tmp_path)
    store = api.ActionApprovalStore()
    env = rec.environment()
    store.approve("run_shell", {"command": "echo here"}, cwd=str(tmp_path), env=env)

    # verify() recomputes the identity and raises on any mismatch.
    with pytest.raises(api.ActionBindingError) as exc:
        store.verify(
            "run_shell", {"command": "echo here"}, cwd=str(tmp_path / "elsewhere"), env=env
        )
    assert exc.value.reason == "cwd_changed"


def test_execution_relevant_env_change_is_refused_but_irrelevant_env_is_not(tmp_path):
    api = _api()
    base = {"PATH": os.environ.get("PATH", ""), "HOME": str(tmp_path), "TERM": "dumb"}
    store = api.ActionApprovalStore()
    store.approve("run_shell", {"command": "echo env"}, cwd=str(tmp_path), env=base)

    # TERM does not change what a command executes -> still valid.
    store.verify(
        "run_shell",
        {"command": "echo env"},
        cwd=str(tmp_path),
        env={**base, "TERM": "xterm-256color"},
    )

    with pytest.raises(api.ActionBindingError) as exc:
        store.verify(
            "run_shell",
            {"command": "echo env"},
            cwd=str(tmp_path),
            env={**base, "PATH": "/tmp/other-bin"},
        )
    assert exc.value.reason == "env_changed"


def test_single_use_approval_cannot_be_replayed_for_another_action(tmp_path):
    api = _api()
    store = api.ActionApprovalStore(ttl_seconds=0.05)
    store.approve("run_shell", {"command": "echo a"}, cwd=str(tmp_path), env={})
    import time

    time.sleep(0.1)
    with pytest.raises(api.ActionBindingError) as exc:
        store.verify("run_shell", {"command": "echo a"}, cwd=str(tmp_path), env={})
    assert exc.value.reason == "expired"


def test_store_records_bindings_for_audit(tmp_path):
    api = _api()
    store = api.ActionApprovalStore()
    binding = store.approve(
        "run_shell", {"command": "echo audit"}, cwd=str(tmp_path), env={"PATH": "/usr/bin"},
        approved_by="owner",
    )
    audit = store.audit_log()
    assert audit[-1]["approved_by"] == "owner"
    assert audit[-1]["binding"] == binding.to_dict()["binding"]
    assert audit[-1]["binding"]["command"] == "echo audit"
    assert audit[-1]["binding"]["exe_path"] is None or audit[-1]["binding"]["exe_sha256"]


def test_shell_tools_without_a_store_keeps_todays_behaviour(tmp_path):
    """Back-compat: the engine call site unchanged means no binding requirement."""
    ex = LocalExecutor(cwd=tmp_path, default_timeout=10)
    try:
        tools = {tool.__name__: tool for tool in shell_tools(ex)}
        result = tools["run_shell"](command="echo legacy")
    finally:
        ex.close()
    assert result["exit_code"] == 0
    assert "legacy" in result["output"]


def test_a_swapped_action_cannot_ride_on_an_approved_one(tmp_path):
    """Loopjacking, engine-shaped: the person read the card and approved `echo one`; the call
    that reaches the execution boundary says `echo two`. The earlier decision must not release
    the replaced action — it is refused (and would be re-asked), and nothing reaches the executor.
    """
    api = _api()
    rec = _Recorder(tmp_path)
    store = api.ActionApprovalStore()
    tools = {tool.__name__: tool for tool in shell_tools(rec, approvals=store)}
    env = rec.environment()
    store.approve("run_shell", {"command": "echo one"}, cwd=str(tmp_path), env=env)

    refused = tools["run_shell"](command="echo two")

    assert refused.get("refused") is True, refused
    assert refused.get("reason") == "command_changed"
    assert rec.calls == [], "the replaced action must not reach the executor"


def test_the_action_identity_check_has_teeth(tmp_path, monkeypatch):
    """否定力：把"绑定到操作身份"这一条撤掉后，**同一个构造**下的同一次替换会被放行。

    上面那条拒绝只有在身份比对真的在跑时才成立。这里把 `_binding_mismatch` 换成"永远匹配"
    （即：不再把批准绑到那个具体操作上），替换后的 action 就真的跑了 —— 所以那条拒绝不是恒真。
    """
    import coworker.permissions as perms

    def approve_and_swap():
        api = _api()
        rec = _Recorder(tmp_path)
        store = api.ActionApprovalStore()
        tools = {tool.__name__: tool for tool in shell_tools(rec, approvals=store)}
        env = rec.environment()
        store.approve("run_shell", {"command": "echo one"}, cwd=str(tmp_path), env=env)
        return tools, rec

    monkeypatch.setattr(perms, "_binding_mismatch", lambda approved, current: (None, ""))
    tools, rec = approve_and_swap()

    released = tools["run_shell"](command="echo two")

    assert released.get("refused") is not True, released
    assert rec.calls == ["echo two"], "with the identity check removed the swap IS released"
