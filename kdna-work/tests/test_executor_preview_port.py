"""WF-14: the project preview port must reach the sandboxed local profile.

``project_profile(..., preview_port=…)`` has always been able to open exactly one loopback port,
and ``build_sandboxed_local_executor`` threads its argument through — but the only production
caller (``executor_policy.PolicyExecutor._build_local``) never passed one, so the sandboxed local
path carried no network at all: Work could start a preview server it could never reach. This pins
both ends of that wiring (the port is kept, and it is what the profile opens).
"""
import inspect

from coworker.tools import executor_policy
from coworker.tools.project_executor import project_profile


def test_the_policy_executor_keeps_and_forwards_the_preview_port(tmp_path):
    executor = executor_policy.PolicyExecutor(cwd=str(tmp_path), preview_port=4123, unattended=True)
    assert executor._preview_port == 4123
    forwarded = inspect.getsource(executor_policy.PolicyExecutor._build_local)
    assert "preview_port=self._preview_port" in forwarded, (
        "the sandboxed local executor must be built with the requested preview port"
    )


def test_the_profile_opens_exactly_the_requested_port(tmp_path):
    workspace = tmp_path / "ws"
    workspace.mkdir()
    profile = project_profile(workspace, [workspace], preview_port=4123)
    assert 'localhost:4123' in profile
    assert profile.count("(allow network-bind network-inbound") == 1
