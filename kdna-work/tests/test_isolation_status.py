"""G3 ① — the isolation fallback becomes visible and refusable *in the product*.

The decision existed and travelled as one JSON line in the session record, and the switch that
refuses the unisolated fallback existed as a config key with no writer anywhere. So "the fallback
is visible and can be refused" was true of the code and false of the product: a person could not
ask "will my commands be sandboxed here?" and could not refuse the answer without hand-editing
`config.toml`.

RED before this change, by observation rather than by assertion style: `executor status` did not
exist (argparse exit 2), `POST`-less `/v1/executor/isolation` was a 404, and the reporting module
did not exist at all.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest


def _runtime(available: bool, *, name: str = "docker", version: str = "24.0.7", detail: str = "stub"):
    return SimpleNamespace(available=available, name=name, version=version, detail=detail)


def _unavailable(**kwargs):
    return _runtime(False, name="", version="", detail="docker: daemon not running")


def _available(**kwargs):
    return _runtime(True)


# --------------------------------------------------------------------------- #
# the report
# --------------------------------------------------------------------------- #


def test_the_status_names_the_fallback_and_how_to_refuse_it():
    from coworker.tools.isolation_status import isolation_status

    status = isolation_status(probe=_unavailable, settings={})
    assert status["decision"]["backend"] == "local"
    assert status["decision"]["fell_back"] is True
    assert status["decision"]["reason"], "the report must carry the reason the session record has"
    # Since G3 ② the interactive fallback lands in the macOS profile on this host, so the honest
    # sentence says *sandboxed* — and the unisolated wording is covered separately below by the
    # host that cannot apply it.
    if status["decision"]["sandboxed_local"]:
        assert "沙箱" in status["text"] and "默认无网络" in status["text"]
    else:
        assert "未隔离" in status["text"]
    assert status["sandbox_tools"]["limits"]["background"]
    assert "interactive_fallback" in status["config_keys"]


def test_a_host_that_cannot_sandbox_the_fallback_says_so(monkeypatch):
    """No silent claim of isolation: without the tool the report says the session is unisolated."""
    from coworker.tools import local_sandbox
    from coworker.tools.isolation_status import isolation_status

    monkeypatch.setattr(local_sandbox, "sandbox_available", lambda: False)
    status = isolation_status(probe=_unavailable, settings={})
    assert status["decision"]["sandboxed_local"] is False
    assert "未隔离" in status["text"]
    assert "interactive_fallback" in status["text"]


def test_the_status_reports_the_container_when_the_runtime_is_available():
    from coworker.tools.isolation_status import isolation_status

    status = isolation_status(probe=_available, settings={})
    assert status["decision"]["backend"] == "container"
    assert status["decision"]["fell_back"] is False
    assert "容器" in status["text"] and "未隔离" not in status["text"]


def test_the_status_reports_a_refusal_instead_of_a_decision():
    """With the fallback refused there is no decision to show — and the key is named."""
    from coworker.tools.isolation_status import isolation_status

    status = isolation_status(probe=_unavailable, settings={"interactive_fallback": False})
    assert status["decision"] is None
    assert status["refused"]["config_key"] == "interactive_fallback"
    assert "拒绝" in status["text"]


def test_the_unattended_path_is_refused_and_names_its_own_key():
    from coworker.tools.isolation_status import isolation_status

    status = isolation_status(probe=_unavailable, settings={}, unattended=True)
    assert status["decision"] is None
    assert status["refused"]["config_key"] == "unattended_local"
    assert status["refused"]["unattended"] is True


def test_the_macos_project_sandbox_is_reported_with_its_scope():
    """Its presence must not be read as "ordinary commands are sandboxed"."""
    from coworker.tools.isolation_status import isolation_status

    status = isolation_status(probe=_unavailable, settings={})
    tools = status["sandbox_tools"]
    assert tools["macos_sandbox_exec"] is True  # this machine has the tool
    # The scope was "project sessions only" until G3 ②; now one generator serves both, and the
    # container backend keeps its own sandbox. The report must state which, not leave it implied.
    assert "项目会话" in tools["covered_scope"]
    assert "一般本地回退" in tools["covered_scope"]


def test_the_probe_runs_once_so_the_report_and_the_decision_cannot_disagree():
    from coworker.tools.isolation_status import isolation_status

    calls: list[int] = []

    def counting(**kwargs):
        calls.append(1)
        return _unavailable()

    isolation_status(probe=counting, settings={})
    assert len(calls) == 1


# --------------------------------------------------------------------------- #
# the product surface: a CLI handle and a read-only route
# --------------------------------------------------------------------------- #


def _run(state: Path, *argv: str) -> int:
    from coworker.home import cli

    return cli.main([*argv, "--state-dir", str(state)])


def test_the_cli_refuses_and_allows_the_fallback(tmp_path, monkeypatch, capsys):
    from coworker.config import global_config_path, executor_settings, update_global_table
    from coworker.tools import executor_container

    monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path))
    monkeypatch.setattr(executor_container, "probe_container_runtime", _unavailable)
    path = global_config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "# hand-written top comment\n"
        '[executor]\nbackend = "container"\n'
        "[review]\nenabled = false  # other table, keep\n",
        encoding="utf-8",
    )

    assert _run(tmp_path, "executor", "fallback", "refuse") == 0
    assert executor_settings()["interactive_fallback"] is False
    written = path.read_text(encoding="utf-8")
    assert "# hand-written top comment" in written
    assert "# other table, keep" in written, "another table's content survives byte for byte"
    # Known limitation of the shared writer, recorded rather than papered over: the table being
    # rewritten is re-serialised, so a comment *inside* it is dropped. Asserted so the behaviour
    # cannot change silently; fixing it belongs to `config.update_global_table`, which the review
    # switch shares, so this unit did not touch it.
    assert '[executor]\nbackend = "container"\ninteractive_fallback = false\n' in written

    assert _run(tmp_path, "executor", "status") == 0
    out = capsys.readouterr().out
    assert "sandbox tool" in out and "未隔离" in out

    assert _run(tmp_path, "executor", "fallback", "allow") == 0
    assert executor_settings()["interactive_fallback"] is True
    assert "unisolated" in capsys.readouterr().out

    # The switch is the same one the session path reads, so a refusal really refuses.
    from coworker.tools.executor_policy import IsolationUnavailable, policy_from_env, select_backend

    update_global_table("executor", {"interactive_fallback": False})
    with pytest.raises(IsolationUnavailable):
        select_backend(policy_from_env(settings=executor_settings()), probe=_unavailable)


def test_the_status_route_serves_the_decision(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from coworker.server import SessionManager, create_app
    from coworker.tools import executor_container

    monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setattr(executor_container, "probe_container_runtime", _unavailable)
    manager = SessionManager(workspace=tmp_path)
    with TestClient(create_app(manager)) as client:
        body = client.get("/v1/executor/isolation").json()
    assert body["decision"]["fell_back"] is True
    assert body["config_keys"]["interactive_fallback"]
    assert ("沙箱" in body["text"]) or ("未隔离" in body["text"]), body["text"]
    assert body["sandbox_tools"]["limits"]["environment"], "the residual env inheritance is named"
