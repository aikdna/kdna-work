"""WG-08 — a capability the sandbox cannot carry is refused by name, not failed opaquely.

Owner ruling (2026-09-25): explicit refusal plus a visible explanation, fail closed, no silent
fallback, no host credentials. RED before this change, by observation: a `git` command under the
sandboxed local fallback ran and failed with the toolchain's own error (`xcrun: unable to load
libxcrun … file system sandbox blocked open()`), and neither the decision nor the status surface
said anything about it.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from coworker.tools.sandbox_capabilities import (
    CAPABILITIES,
    command_capability,
    probe_capabilities,
    refusal_payload,
)


# --------------------------------------------------------------------------- #
# which command needs which capability
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "command, expected",
    [
        ("git status", "git"),
        ("/usr/bin/git log --oneline", "git"),
        ("cd sub && git log", "git"),
        ("git log | head -5", "git"),
        ("GIT_PAGER=cat git diff", "git"),
        ("sudo git status", "git"),
        ("echo git", None),
        ('echo "git is useful"', None),
        ("ls -la", None),
        ("", None),
    ],
)
def test_the_head_of_each_segment_decides(command, expected):
    assert command_capability(command) == expected


@pytest.mark.parametrize(
    "command",
    [
        # The two shapes that used to card and then be refused by name (Owner 摩擦预算: a card
        # that can only be refused is itself an interruption).
        "env GIT_PAGER=cat git status",     # assignment *after* the wrapper
        "sudo -u root git fetch",           # a wrapper's own argument
        # Other wrapper arguments the same walk must now survive.
        "sudo --user root git log",
        "sudo -uroot git log",
        "sudo -n -u root git log",
        "sudo -- git log",
        "env -i A=1 git status",
        "env --chdir=/tmp git status",
        "env -u git git status",            # unsets a variable named `git`, then still runs git
        "nice -n 5 git status",
        "ionice -c 2 -n 7 git log",
        "time -p git status",
        "nohup git fetch",
        "setsid -w git log",
        "stdbuf -o L git status",
        "command -- git status",
        "exec -a name git status",
        "xargs -n 1 git status",
        "cd sub && sudo -u root git log",
    ],
)
def test_a_wrapper_argument_does_not_hide_the_head(command):
    assert command_capability(command) == "git", command


@pytest.mark.parametrize(
    "command",
    [
        # Strictly additive: these must NOT be named `git`, or the sandbox would refuse a command
        # it can actually run (the one outcome this module must never produce).
        "sudo -u git status",               # `git` is the *user*, not the command
        "sudo -g git whoami",
        "env -u git status",                # unsets a variable named `git`
        "xargs -n 1 echo git",
        "time --unknown-flag git status",
        "sudo --some-unknown-flag git status",
        "sudo -Z git status",               # an undescribed flag could take a value → unknowable
    ],
)
def test_an_undescribed_flag_makes_the_head_unknown_rather_than_guessed(command):
    assert command_capability(command) is None, command


@pytest.mark.parametrize(
    "command",
    [
        # Named limits, pinned so they cannot be mistaken for coverage: the head is inside a shell
        # string or a program, and the table does not follow either. Today's behaviour stands.
        "sh -c 'git status'",
        "bash -lc 'git log'",
        'python3 -c "import subprocess; subprocess.run([\'git\', \'status\'])"',
    ],
)
def test_a_head_hidden_in_a_shell_string_is_a_named_limit(command):
    assert command_capability(command) is None, command


# --------------------------------------------------------------------------- #
# the probe measures, it does not guess
# --------------------------------------------------------------------------- #


def test_a_failing_probe_reports_the_capability_with_its_measured_detail(monkeypatch):
    from coworker.tools import sandbox_capabilities as module

    monkeypatch.setattr(module, "sandbox_available", lambda: True)
    module._CACHE.clear()
    calls: list[tuple] = []

    def runner(profile, cwd, probe, timeout):
        calls.append((profile, cwd, probe))
        return SimpleNamespace(returncode=1, stdout="", stderr="sandbox blocked open()\r\nmore")

    gaps = probe_capabilities("(version 1)", cwd="/work", runner=runner)
    assert [gap["capability"] for gap in gaps] == ["git"]
    assert gaps[0]["reason"] == "sandbox_capability_denied"
    assert "sandbox blocked open()" in gaps[0]["detail"]
    assert calls == [("(version 1)", "/work", CAPABILITIES["git"]["probe"])]
    # Cached per profile: a session build and a status report do not pay twice.
    probe_capabilities("(version 1)", cwd="/work", runner=runner)
    assert len(calls) == 1
    module._CACHE.clear()


def test_a_working_probe_reports_no_gap(monkeypatch):
    from coworker.tools import sandbox_capabilities as module

    monkeypatch.setattr(module, "sandbox_available", lambda: True)
    module._CACHE.clear()
    gaps = probe_capabilities(
        "(version 1)", cwd="/work", runner=lambda *a, **k: SimpleNamespace(returncode=0, stdout="git version 2", stderr="")
    )
    assert gaps == ()
    module._CACHE.clear()


def test_no_sandbox_tool_means_no_capability_question(monkeypatch):
    from coworker.tools import sandbox_capabilities as module

    monkeypatch.setattr(module, "sandbox_available", lambda: False)
    assert probe_capabilities("(version 1)", cwd="/work") == ()


def test_a_probe_that_cannot_run_is_a_gap_not_a_crash(monkeypatch):
    from coworker.tools import sandbox_capabilities as module

    monkeypatch.setattr(module, "sandbox_available", lambda: True)
    module._CACHE.clear()

    def boom(*args, **kwargs):
        raise OSError("no exec")

    gaps = probe_capabilities("(version 1)", cwd="/work", runner=boom)
    assert gaps and gaps[0]["capability"] == "git" and "probe failed" in gaps[0]["detail"]
    module._CACHE.clear()


def test_the_refusal_payload_carries_the_reason_and_the_way_forward():
    gap = {
        "capability": "git",
        "reason": "sandbox_capability_denied",
        "text": CAPABILITIES["git"]["text"],
        "next_step": CAPABILITIES["git"]["next_step"],
        "detail": "xcrun: unable to load libxcrun",
    }
    payload = refusal_payload("git status", "/work", gap)
    assert payload["refused"] is True and payload["error"] == "sandbox_capability_denied"
    assert payload["capability"] == "git" and payload["exit_code"] is None
    assert "显式拒绝" in payload["output"] and "容器后端" in payload["output"]
    assert "xcrun" in payload["output"], "the measured detail travels with the refusal"


# --------------------------------------------------------------------------- #
# the executor refuses before anything runs
# --------------------------------------------------------------------------- #


def test_the_executor_refuses_a_gapped_command_without_running_it(monkeypatch, tmp_path):
    from coworker.tools import local_sandbox
    from coworker.tools.shell import LocalExecutor

    executed: list[str] = []

    monkeypatch.setattr(local_sandbox, "sandbox_available", lambda: True)
    executor = local_sandbox.SandboxedLocalExecutor.__new__(local_sandbox.SandboxedLocalExecutor)
    executor._sandbox_profile = "(version 1)"
    executor._sandbox_gaps = ({"capability": "git", "reason": "sandbox_capability_denied",
                             "text": CAPABILITIES["git"]["text"], "next_step": CAPABILITIES["git"]["next_step"],
                             "detail": "measured"},)
    executor.cwd = str(tmp_path)
    monkeypatch.setattr(LocalExecutor, "run", lambda self, command, timeout=None: executed.append(command) or {"exit_code": 0})

    refused = executor.run("git status")
    assert refused["refused"] is True and refused["capability"] == "git"
    assert executed == [], "a refused capability must not reach the shell at all"
    assert executor.sandbox_gaps[0]["capability"] == "git"


# --------------------------------------------------------------------------- #
# the decision and the status surface carry the fact
# --------------------------------------------------------------------------- #


def test_the_decision_names_the_refused_capabilities(monkeypatch, tmp_path):
    from coworker.tools import sandbox_capabilities
    from coworker.tools import local_sandbox
    from coworker.tools.executor_policy import BackendPolicy, build_policy_executor

    workspace = tmp_path / "ws"
    workspace.mkdir()

    class _Info:
        available = False
        name = ""
        version = ""
        detail = "stub: no runtime"

    monkeypatch.setattr(local_sandbox, "sandbox_available", lambda: True)
    monkeypatch.setattr(
        sandbox_capabilities, "probe_capabilities",
        lambda profile, **kwargs: (
            {"capability": "git", "reason": "sandbox_capability_denied", "text": "t", "next_step": "n", "detail": "d"},
        ),
    )
    executor = build_policy_executor(
        BackendPolicy(), cwd=workspace, probe=lambda **_: _Info(), sandbox_roots=[(workspace, True)]
    )
    decision = executor.backend_decision.to_dict()
    assert decision["sandboxed_local"] is True
    assert [gap["capability"] for gap in decision["sandbox_gaps"]] == ["git"]
    executor.close()


def test_the_status_surface_reports_what_the_sandbox_refuses(monkeypatch, tmp_path):
    from coworker.tools import sandbox_capabilities
    from coworker.tools import local_sandbox
    from coworker.tools.isolation_status import isolation_status

    class _Info:
        available = False
        name = ""
        version = ""
        detail = "stub: no runtime"

    monkeypatch.setattr(local_sandbox, "sandbox_available", lambda: True)
    monkeypatch.setattr(
        sandbox_capabilities, "probe_capabilities",
        lambda profile, **kwargs: (
            {"capability": "git", "reason": "sandbox_capability_denied", "text": "t", "next_step": "n", "detail": "d"},
        ),
    )
    status = isolation_status(
        probe=lambda **_: _Info(), settings={"backend": "local"}, workspace=str(tmp_path)
    )
    assert status["sandbox_capabilities"]["probed"] is True
    assert [gap["capability"] for gap in status["sandbox_capabilities"]["refused"]] == ["git"]
    assert "git" in status["text"] and "显式拒绝" in status["text"]


def test_the_status_surface_says_unprobed_without_a_workspace(monkeypatch):
    from coworker.tools.isolation_status import isolation_status

    class _Info:
        available = False
        name = ""
        version = ""
        detail = "stub: no runtime"

    status = isolation_status(probe=lambda **_: _Info(), settings={"backend": "local"})
    assert status["sandbox_capabilities"]["probed"] is False
    assert status["sandbox_capabilities"]["refused"] == []


# --------------------------------------------------------------------------- #
# the real host (what makes this a measurement rather than a claim)
# --------------------------------------------------------------------------- #


@pytest.mark.skipif(
    not __import__("coworker.tools.local_sandbox", fromlist=["x"]).sandbox_available(),
    reason="needs the macOS sandbox tool",
)
def test_the_real_profile_is_probed_on_this_host(tmp_path):
    """On this machine the profile really cannot carry `git` — measured, not assumed."""
    from coworker.tools.local_sandbox import build_sandboxed_local_executor

    executor = build_sandboxed_local_executor(cwd=tmp_path, roots=[(tmp_path, True)])
    try:
        gaps = executor.sandbox_gaps
        # The measurement stands either way; what must hold is that a reported gap really refuses.
        refused = executor.run("git status")
        if gaps:
            assert gaps[0]["capability"] == "git" and gaps[0]["detail"]
            assert refused["refused"] is True and refused["error"] == "sandbox_capability_denied"
        else:
            assert "refused" not in refused, "a working capability must not be refused"
    finally:
        executor.close()
