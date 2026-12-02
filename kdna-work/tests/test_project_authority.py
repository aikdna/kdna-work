from pathlib import Path
from types import SimpleNamespace

import pytest

from coworker.permissions import PermissionEngine, Mode
from coworker.project_authority import configure_project_authority
from coworker.tools.registry import ToolRegistry
from coworker.tools.project_executor import project_profile


class Executor:
    def __init__(self, workspace, *, writable_roots, validator, container=None):
        self.validator = validator
        self.workspace = workspace
        self.closed = False

    def check(self):
        self.validator()

    def close(self):
        self.closed = True

    def interrupt_now(self):
        pass


def configured(tmp_path, monkeypatch, *, reviewer=False, trusted=True, validator=lambda: None):
    monkeypatch.setattr("coworker.project_authority.ProjectExecutor", Executor)
    root = tmp_path / "project"
    root.mkdir()
    source, scratch = root / "source", root / "scratch"
    source.mkdir(); scratch.mkdir()
    engine = SimpleNamespace(permissions=PermissionEngine(root), registry=ToolRegistry(), approvals=None)
    configure_project_authority(engine, workspace=root, reviewer=reviewer,
        trusted=trusted, validator=validator,
        read_only_roots=[source] if reviewer else [], writable_roots=[scratch] if reviewer else [root])
    return engine, root


def test_project_authorization_covers_the_whole_file_family_and_execution(tmp_path, monkeypatch):
    engine, root = configured(tmp_path, monkeypatch)
    for tool, args in [
        ("write_file", {"path": "app.py", "content": "ok"}),
        ("replace_in_file", {"path": "app.py", "old_text": "ok", "new_text": "yes"}),
        ("run_shell", {"command": "python3 -m unittest discover -s tests"}),
    ]:
        verdict = engine.permissions.evaluate(tool, args)
        assert verdict.allowed and verdict.rung == "project"
    assert engine.permissions.mode is Mode.INTERACTIVE
    assert not engine.permissions.session_allow_tools


def test_project_scope_does_not_authorize_external_or_destructive_actions(tmp_path, monkeypatch):
    engine, root = configured(tmp_path, monkeypatch)
    assert not engine.permissions.evaluate("write_file", {"path": "../outside"}).allowed
    assert engine.permissions.evaluate("run_shell", {"command": "rm app.py"}).needs_user
    metadata = SimpleNamespace(category="connector", requires_approval=True)
    assert engine.permissions.evaluate("send_message", {"target": "other"}, metadata).needs_user
    assert not engine.permissions.evaluate("write_file", {"path": ".codex/config.toml"}).allowed


def test_review_source_readonly_scratch_writable(tmp_path, monkeypatch):
    engine, root = configured(tmp_path, monkeypatch, reviewer=True)
    assert not engine.permissions.evaluate("write_file", {"path": "source/app.py"}).allowed
    assert engine.permissions.evaluate("write_file", {"path": "scratch/test_app.py"}).allowed
    (root / "scratch" / "escape").symlink_to(root / "source", target_is_directory=True)
    assert not engine.permissions.evaluate("write_file", {"path": "scratch/escape/app.py"}).allowed


def test_ask_policy_stays_interactive_and_revocation_is_live(tmp_path, monkeypatch):
    revoked = False
    def validator():
        if revoked:
            raise RuntimeError("revoked")
    engine, root = configured(tmp_path, monkeypatch, trusted=False, validator=validator)
    assert engine.permissions.evaluate("write_file", {"path": "app.py"}).needs_user
    revoked = True
    with pytest.raises(RuntimeError, match="revoked"):
        engine.permissions.evaluate("read_file", {"path": "app.py"})


def test_project_profile_has_no_global_home_or_network_allow(tmp_path):
    profile = project_profile(tmp_path, [tmp_path / "scratch"])
    assert "(deny default)" in profile and "allow default" not in profile
    assert '(subpath "/System")' not in profile
    assert '(subpath "/usr")' not in profile
    assert "allow network" not in profile
    assert 'import "dyld-support.sb"' in profile
    assert "require-not" in profile and "git|agents|codex" in profile


def test_preview_profile_only_binds_assigned_loopback_port(tmp_path):
    profile = project_profile(tmp_path, [tmp_path], preview_port=18473)
    assert 'local ip "localhost:18473"' in profile
    assert "network-outbound" not in profile
    with pytest.raises(ValueError):
        project_profile(tmp_path, [tmp_path], preview_port=22)


def test_preview_origin_exactly_matches_assigned_literal():
    from coworker.tools.project_preview import same_preview_origin
    assert same_preview_origin("http://127.0.0.1:18473/app?x=1", 18473)
    for url in ("http://localhost:18473/", "http://127.0.0.1:18474/", "https://127.0.0.1:18473/",
                "http://user@127.0.0.1:18473/", "http://192.168.1.1:18473/", "file:///etc/passwd"):
        assert not same_preview_origin(url, 18473)


def test_each_project_scope_requires_fresh_explicit_approval(tmp_path):
    metadata = SimpleNamespace(category="project", requires_approval=True)
    permissions = PermissionEngine(tmp_path, mode=Mode.AUTO,
        session_allow_tools={"delegate_project_task", "continue_project_task"})
    for name in ("delegate_project_task", "continue_project_task"):
        verdict = permissions.evaluate(name, {"title": "another project"}, metadata)
        assert verdict.needs_user and not verdict.allowed


def test_authorized_root_replacement_is_not_silently_followed(tmp_path, monkeypatch):
    from coworker.tools.project_executor import ProjectExecutor
    from coworker.tools.executor_policy import IsolationUnavailable
    root = tmp_path / "project"; root.mkdir()
    foreign = tmp_path / "other"; foreign.mkdir()
    # A placeholder container avoids any platform probe or process; this test
    # only checks the host's identity binding before a backend could start.
    executor = ProjectExecutor(root, validator=lambda: None, container=object())
    root.rename(tmp_path / "old-project")
    root.symlink_to(foreign, target_is_directory=True)
    with pytest.raises(IsolationUnavailable, match="root_replaced"):
        executor.check()


def test_project_group_close_covers_exited_leader_once(monkeypatch):
    from coworker.tools.project_executor import _MacShell
    signals = []
    monkeypatch.setattr("coworker.tools.project_executor.os.killpg", lambda pid, sig: signals.append((pid, sig)))
    shell = object.__new__(_MacShell)
    shell._owned_group = SimpleNamespace(pid=18473, poll=lambda: 0, wait=lambda timeout: 0)
    shell.close()
    shell.close()
    assert [pid for pid, _ in signals] == [18473, 18473]
    assert shell._owned_group is None


def test_reused_container_cannot_fall_back_when_lazy_start_fails(tmp_path, monkeypatch):
    from coworker.tools import executor_policy as api
    available = api.ContainerRuntimeInfo(available=True, name="synthetic", version="1.0.0", detail="fixture")
    prior = api.PolicyExecutor(cwd=tmp_path, unattended=False, probe=lambda: available)
    engine = SimpleNamespace(permissions=PermissionEngine(tmp_path), registry=ToolRegistry(),
                             approvals=None, executor=prior)
    configure_project_authority(engine, workspace=tmp_path, validator=lambda: None)
    def start_failure(**kwargs):
        raise api.ContainerStartError("synthetic start failure")
    def forbidden_local(**kwargs):
        pytest.fail("a project container failure must never start an unrestricted local shell")
    monkeypatch.setattr(api, "ContainerExecutor", start_failure)
    monkeypatch.setattr(api, "LocalExecutor", forbidden_local)
    try:
        assert engine.executor._container is prior
        with pytest.raises(api.IsolationUnavailable, match="refusing to run unattended"):
            engine.executor.run("printf must-not-run")
    finally:
        engine.executor.close()
