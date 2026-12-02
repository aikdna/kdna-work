"""Phase 0 - backend selection policy (plan section 4.5 / 7 stage 0).

The rule under test: isolation is the preferred backend, an interactive session may
fall back to local execution *explicitly and visibly*, and an unattended path
(scheduled / event / webhook) is never allowed to fall back silently - it either
gets the isolated backend or it refuses with an error.
"""

from __future__ import annotations

import dataclasses

import pytest


def _api():
    from coworker.tools import executor_policy

    assert hasattr(executor_policy, "select_backend"), (
        "backend-selection policy missing (RED before the Phase 0 implementation)"
    )
    return executor_policy


def _unavailable(detail="no container runtime on this host"):
    api = _api()
    return api.ContainerRuntimeInfo(available=False, name=None, version=None, detail=detail)


def _available(name="docker", version="29.0.0"):
    api = _api()
    return api.ContainerRuntimeInfo(
        available=True, name=name, version=version, detail="server reachable"
    )


def test_default_policy_prefers_isolation_and_forbids_silent_unattended_local():
    api = _api()
    policy = api.BackendPolicy()
    assert policy.preferred is api.Backend.CONTAINER
    assert policy.allow_interactive_local_fallback is True
    assert policy.allow_unattended_local_fallback is False


def test_available_runtime_selects_the_isolated_backend():
    api = _api()
    decision = api.select_backend(api.BackendPolicy(), unattended=False, probe=_available)
    assert decision.backend is api.Backend.CONTAINER
    assert decision.fell_back is False
    assert decision.runtime == "docker"
    assert "docker" in decision.reason


def test_interactive_session_may_fall_back_to_local_visibly(tmp_path):
    api = _api()
    decision = api.select_backend(api.BackendPolicy(), unattended=False, probe=_unavailable)
    assert decision.backend is api.Backend.LOCAL
    assert decision.fell_back is True
    assert "fallback" in decision.reason or "fall back" in decision.reason
    assert "isolat" in decision.reason, decision.reason


def test_unattended_path_refuses_instead_of_falling_back(tmp_path):
    api = _api()
    with pytest.raises(api.IsolationUnavailable) as exc:
        api.select_backend(api.BackendPolicy(), unattended=True, probe=_unavailable)
    assert "unattended" in str(exc.value)
    assert "no container runtime" in str(exc.value)


def test_unattended_local_requires_explicit_optin_with_a_reason():
    api = _api()
    # An opt-in without a recorded justification is refused: the fallback must be a
    # decision, not a convenience.
    with pytest.raises(ValueError):
        api.BackendPolicy(allow_unattended_local_fallback=True)
    policy = api.BackendPolicy(
        allow_unattended_local_fallback=True,
        unattended_local_justification="Owner accepted local execution for the 0.1.0 dry run",
    )
    decision = api.select_backend(policy, unattended=True, probe=_unavailable)
    assert decision.backend is api.Backend.LOCAL
    assert "Owner accepted" in decision.reason


def test_explicit_local_preference_is_still_refused_for_unattended_without_optin():
    api = _api()
    policy = api.BackendPolicy(preferred=api.Backend.LOCAL)
    local = api.select_backend(policy, unattended=False, probe=_available)
    assert local.backend is api.Backend.LOCAL
    with pytest.raises(api.IsolationUnavailable):
        api.select_backend(policy, unattended=True, probe=_available)


def test_strict_isolation_policy_never_falls_back_interactively_either():
    api = _api()
    policy = api.BackendPolicy(allow_interactive_local_fallback=False)
    with pytest.raises(api.IsolationUnavailable):
        api.select_backend(policy, unattended=False, probe=_unavailable)


def test_build_executor_returns_local_for_interactive_and_refuses_unattended(tmp_path):
    api = _api()
    policy = api.BackendPolicy()
    executor = api.build_executor(policy, cwd=tmp_path, unattended=False, probe=_unavailable)
    try:
        assert type(executor).__name__ == "LocalExecutor"
        assert executor.environment() is not None
    finally:
        executor.close()
    with pytest.raises(api.IsolationUnavailable):
        api.build_executor(policy, cwd=tmp_path, unattended=True, probe=_unavailable)


def test_policy_carries_no_hard_floor_switch():
    """Evidence that the hard floor is not a policy knob: nothing in the backend
    policy can relax it, and the dataclass is frozen."""
    api = _api()
    names = {field.name for field in dataclasses.fields(api.BackendPolicy)}
    assert not {name for name in names if "hard_floor" in name or "floor" in name}
    policy = api.BackendPolicy()
    with pytest.raises(dataclasses.FrozenInstanceError):
        policy.preferred = api.Backend.LOCAL  # type: ignore[misc]
