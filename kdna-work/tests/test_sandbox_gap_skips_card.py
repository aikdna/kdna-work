"""WG-08 follow-up: a command the sandbox cannot run must not produce an approval card first.

Owner 摩擦预算 2026-09-25 (`docs/integration/owner-decisions-20260925-frictionless-assistant.md`,
执行口径 2): *"注定会被拒的卡"本身就是一次不该发生的打断*; the workspace target is **0 次打断**.

RED before this change, by observation: with the sandboxed local fallback in use, an unlisted
command reaches `PermissionEngine._decide`'s last line — `Decision(False, "需要你确认",
needs_user=True)` — and the card is emitted *before* the executor ever measures that the command's
head needs a capability this profile cannot carry (`git` on this host). The person answers a card
whose answer could not change anything; the command is then refused anyway.

The fix is one funnel step: when a decision would **ask**, ask the executor that will run it
whether this command needs a missing capability. If it does, refuse by name — no card.

Direction of the change (asserted below): an *ask* can become a *refusal*; nothing becomes
looser, no existing refusal is touched, and a missing measurement keeps the card.
"""

from __future__ import annotations

import pytest

GAP = {
    "capability": "git",
    "reason": "sandbox_capability_denied",
    "text": "档内无法运行 git：本机实测 Xcode 工具链被档拦。",
    "next_step": "要跑 git：用容器后端，或明确接受不设限会话。",
    "detail": "xcrun: unable to load libxcrun",
}


def _engine(**kwargs):
    from coworker.permissions import PermissionEngine

    return PermissionEngine(**kwargs)


def _git_only(command: str):
    """A gap callable shaped exactly like `SandboxedLocalExecutor.capability_gap`."""
    from coworker.tools.sandbox_capabilities import command_capability

    return GAP if command_capability(command) == "git" else None


# --------------------------------------------------------------------------- #
# the fix: the ask becomes a named refusal
# --------------------------------------------------------------------------- #


def test_a_command_the_sandbox_cannot_run_is_refused_without_a_card(tmp_path):
    engine = _engine(workspace_root=tmp_path, sandbox_gap=_git_only)

    decision = engine.evaluate("run_shell", {"command": "git status"})

    assert decision.allowed is False
    assert decision.needs_user is False, "no card: the answer could not have changed anything"
    assert decision.sandbox_capability == "git"
    assert "档内无法运行 git" in decision.reason and "要跑 git" in decision.reason
    assert "xcrun" in decision.reason, "the measured detail rides along"


def test_the_same_shape_is_found_after_a_cd_or_a_bare_wrapper(tmp_path):
    """`cd x && git log` / `env git status` / `nohup git fetch` — the head is still `git`."""
    engine = _engine(workspace_root=tmp_path, sandbox_gap=_git_only)
    for command in ("cd /tmp && git log", "env git status", "nohup git fetch"):
        assert engine.evaluate("run_shell", {"command": command}).needs_user is False, command


def test_the_two_formerly_missed_shapes_no_longer_card(tmp_path):
    """The two named misses from the previous unit now refuse by name instead of interrupting.

    `env GIT_PAGER=cat git …` (an assignment *after* the wrapper) and `sudo -u root git …`
    (a wrapper's own argument) used to leave a head that was not `git`: the card appeared and the
    executor then refused. The walker now resolves both, so the person is not asked a question
    whose answer cannot change anything (Owner 摩擦预算, workspace target: 0 interruptions).
    """
    engine = _engine(workspace_root=tmp_path, sandbox_gap=_git_only)

    for command in ("env GIT_PAGER=cat git status", "sudo -u root git fetch"):
        decision = engine.evaluate("run_shell", {"command": command})
        assert decision.needs_user is False, command
        assert decision.sandbox_capability == "git", command
        assert "档内无法运行 git" in decision.reason, command


def test_the_remaining_named_limits_still_ask(tmp_path):
    """Strictly additive: a head the walk cannot prove keeps today's card, never a refusal.

    Pinned here so the remaining holes are named rather than mistaken for coverage: a head hidden
    inside a shell string (`sh -c 'git …'`), one hidden inside a program, and a wrapper flag the
    table does not describe (which could take a value — `sudo -u git …` names a *user*).
    """
    engine = _engine(workspace_root=tmp_path, sandbox_gap=_git_only)

    for command in (
        "sh -c 'git status'",
        "bash -lc 'git log'",
        "sudo --some-unknown-flag git status",
        "sudo -u git status",
    ):
        decision = engine.evaluate("run_shell", {"command": command})
        assert decision.needs_user is True, command
        assert decision.sandbox_capability == "", command


# --------------------------------------------------------------------------- #
# nothing else moves: still fail closed, still ask for everything that is not a gap
# --------------------------------------------------------------------------- #


def test_an_unlisted_command_that_has_no_gap_still_asks(tmp_path):
    engine = _engine(workspace_root=tmp_path, sandbox_gap=_git_only)

    decision = engine.evaluate("run_shell", {"command": "python3 -c print(1)"})

    assert decision.allowed is False and decision.needs_user is True, "the card is unchanged"


def test_without_a_measurement_the_card_stays(tmp_path):
    """No sandbox conclusion (container backend, no sandbox tool, non-shell call) → today's shape."""
    plain = _engine(workspace_root=tmp_path)
    assert plain.evaluate("run_shell", {"command": "git status"}).needs_user is True

    none_gate = _engine(workspace_root=tmp_path, sandbox_gap=lambda command: None)
    assert none_gate.evaluate("run_shell", {"command": "git status"}).needs_user is True


def test_a_broken_measurement_keeps_the_card(tmp_path):
    """fail closed: an unmeasurable gap is *not* a refusal, it is the question we had before."""
    def boom(command):
        raise RuntimeError("probe unavailable")

    decision = _engine(workspace_root=tmp_path, sandbox_gap=boom).evaluate(
        "run_shell", {"command": "git status"}
    )
    assert decision.needs_user is True and decision.sandbox_capability == ""


def test_the_gate_only_speaks_for_shell_commands(tmp_path):
    """A file write is never a shell head, so the gate cannot turn it into a refusal."""
    engine = _engine(workspace_root=tmp_path, sandbox_gap=_git_only)

    decision = engine.evaluate("write_file", {"path": str(tmp_path / "a.txt"), "content": "x"})

    assert decision.needs_user is True and decision.sandbox_capability == ""


def test_no_existing_refusal_is_touched(tmp_path):
    """A terminal refusal returns before the gate, so it keeps its own marker (阶段 17i)."""
    engine = _engine(workspace_root=tmp_path, sandbox_gap=_git_only)

    protected = engine.evaluate("run_shell", {"command": "echo x > .git/config"})

    assert protected.allowed is False and protected.needs_user is False
    assert protected.protected_path, "the protected path's own verdict, not the gap's"
    assert protected.sandbox_capability == ""


def test_a_bulk_delete_still_asks(tmp_path):
    """A bulk delete is an escalation the person must still answer — `rm` is not a known gap."""
    engine = _engine(workspace_root=tmp_path, sandbox_gap=_git_only)

    decision = engine.evaluate(
        "run_shell", {"command": "rm " + " ".join(f"f{i}.txt" for i in range(60))}
    )

    assert decision.needs_user is True and decision.sandbox_capability == ""


def test_a_read_only_mode_refuses_before_the_gate(tmp_path):
    from coworker.permissions import Mode

    engine = _engine(workspace_root=tmp_path, mode=Mode.PLAN, sandbox_gap=_git_only)

    decision = engine.evaluate("run_shell", {"command": "git status"})

    assert decision.needs_user is False and decision.sandbox_capability == ""


def test_an_authorised_command_is_still_allowed(tmp_path):
    """The gate sits on the ask path only: an allowlisted command is not turned into a refusal."""
    engine = _engine(workspace_root=tmp_path, sandbox_gap=_git_only,
                     allowed_commands=["git"])

    decision = engine.evaluate("run_shell", {"command": "git status"})

    assert decision.allowed is True and decision.sandbox_capability == ""


# --------------------------------------------------------------------------- #
# one judgement, two callers: the card that is skipped says what the refusal would have said
# --------------------------------------------------------------------------- #


@pytest.mark.skipif(
    not __import__("coworker.tools.local_sandbox", fromlist=["sandbox_available"]).sandbox_available(),
    reason="needs the macOS sandbox tool",
)
def test_the_funnel_and_the_executor_agree_on_a_real_profile(tmp_path):
    from coworker.tools.local_sandbox import build_sandboxed_local_executor

    executor = build_sandboxed_local_executor(cwd=tmp_path, roots=[(tmp_path, True)])
    if not executor.sandbox_gaps:  # a host whose profile *can* run git: nothing to assert
        pytest.skip("this host's profile can run git")

    engine = _engine(workspace_root=tmp_path, sandbox_gap=executor.capability_gap)
    decision = engine.evaluate("run_shell", {"command": "git status"})
    refusal = executor.run("git status")

    assert decision.needs_user is False and refusal["refused"] is True
    assert decision.reason == refusal["output"], "the card's replacement and the refusal agree"


# --------------------------------------------------------------------------- #
# wiring: the engine hands the executor's own measurement to the funnel
# --------------------------------------------------------------------------- #


class _StubProvider:
    def complete(self, *args, **kwargs):  # pragma: no cover - never called here
        raise AssertionError("no model call in this test")


def _policy_executor(tmp_path, *, container: bool):
    """A real `PolicyExecutor` with an injected probe: a container runtime, or the local fallback."""
    from coworker.tools.executor_container import ContainerRuntimeInfo
    from coworker.tools.executor_policy import BackendPolicy, PolicyExecutor

    def probe(*_args, **_kwargs):  # `select_backend` calls the probe with no arguments
        return ContainerRuntimeInfo(
            available=container, name="stub" if container else None, version=None,
            detail="test probe",
        )

    return PolicyExecutor(cwd=tmp_path, policy=BackendPolicy(), unattended=False, probe=probe)


def _sandboxed_executor(tmp_path):
    """The sandboxed local fallback's shape: a real policy executor + a measured gap."""
    base = _policy_executor(tmp_path, container=False)

    class Sandboxed(type(base)):
        def capability_gap(self, command):
            return GAP if _git_only(command) else None

    return Sandboxed(cwd=tmp_path, policy=base.policy, unattended=False, probe=base._probe)


def test_the_policy_executor_forwards_the_measurement(tmp_path):
    """The real delegation: the funnel's callable reaches the executor that will run it."""
    executor = _sandboxed_executor(tmp_path)

    assert executor.capability_gap("git status")["capability"] == "git"
    assert executor.capability_gap("python3 -c pass") is None


def test_a_container_backend_answers_none_without_starting_anything(tmp_path):
    """No measurement exists on that path, and asking must not resolve (start) a container."""
    executor = _policy_executor(tmp_path, container=True)

    assert executor.capability_gap("git status") is None
    assert executor._inner is None, "the check must not have started a container"


@pytest.mark.skipif(
    not __import__("coworker.tools.local_sandbox", fromlist=["sandbox_available"]).sandbox_available(),
    reason="needs the macOS sandbox tool",
)
def test_the_real_session_path_refuses_git_without_a_card(tmp_path, monkeypatch):
    """The real `build_engine` wiring on this host — no monkeypatch, no stub, no model round.

    A session built the way a real interactive session is built gets the sandboxed local
    fallback here, so the funnel answers from a *measured* profile: `git` is refused by name
    with no card, `python3` keeps today's card. (A model round is not needed to see this and is
    recorded as not_run in the unit's evidence.)
    """
    from coworker import agent as agent_module
    from coworker.agents import cowork_agent

    monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path / "state"))
    engine = agent_module.build_engine(
        agent=cowork_agent(), workspace=tmp_path, provider=_StubProvider()
    )
    if engine.permissions.sandbox_gap("git status") is None:
        pytest.skip("this host's profile can run git")

    git = engine.permissions.evaluate("run_shell", {"command": "git status"})
    other = engine.permissions.evaluate("run_shell", {"command": "python3 -c pass"})

    assert git.allowed is False and git.needs_user is False and git.sandbox_capability == "git"
    assert "档内无法运行 git" in git.reason
    assert other.needs_user is True, "everything that is not a gap keeps the card"


def test_build_engine_hands_the_executors_measurement_to_the_funnel(tmp_path, monkeypatch):
    from coworker import agent as agent_module
    from coworker.agents import code_agent

    monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setattr(
        agent_module, "build_policy_executor", lambda *a, **k: _sandboxed_executor(tmp_path)
    )
    engine = agent_module.build_engine(
        agent=code_agent(), workspace=tmp_path, provider=_StubProvider()
    )
    assert engine.permissions.sandbox_gap is not None
    assert engine.permissions.sandbox_gap("git status")["capability"] == "git"
    assert engine.permissions.evaluate("run_shell", {"command": "git status"}).needs_user is False

    container = _policy_executor(tmp_path, container=True)
    monkeypatch.setattr(agent_module, "build_policy_executor", lambda *a, **k: container)
    other = agent_module.build_engine(
        agent=code_agent(), workspace=tmp_path, provider=_StubProvider()
    )
    # The gate exists (it is on the wrapper) but answers None: a backend with no measurement keeps
    # today's shape — and asking never started the container.
    assert other.permissions.sandbox_gap("git status") is None
    assert other.permissions.evaluate("run_shell", {"command": "git status"}).needs_user is True
    assert container._inner is None, "the check must not have started a container"


# R3-a (读于 62270aa6): the funnel's default sentence is not card-only — the same
# `decision.reason` is written into the audit row (`engine.py` `_audit(..., reason=decision.reason)`)
# and rendered verbatim by `AuditView.tsx`, while the card used to hide it by matching the English
# literal. The default must therefore be the product's own language.
def test_the_default_approval_reason_is_product_language(tmp_path):
    import re
    engine = _engine(workspace_root=tmp_path)
    decision = engine.evaluate("run_shell", {"command": "ls -la"})
    assert decision.allowed is False and decision.needs_user is True, decision
    assert decision.reason, "the default must still say why it asked"
    # Two assertions together are what make this decisive. The old default was the English
    # boilerplate "requires approval" — only *two* ASCII words — so a "three consecutive words"
    # regex lets it through. Require the product's own (CJK) language and forbid the two-word
    # ASCII boilerplate shape; either one alone is not enough to catch the old shape.
    assert re.search(r"[\u4e00-\u9fff]", decision.reason), decision.reason
    assert not re.search(r"[A-Za-z]{3,}\s+[A-Za-z]{3,}", decision.reason), decision.reason
