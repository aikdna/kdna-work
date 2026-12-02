"""The project-delegation card offers a scope choice, and only that card can grant it.

The user-facing contract: a project delegation asks a *scope* question ("one action at
a time" vs "this project's own folder"), the answer the user clicks wins over whatever
the model put in the call, the grant is single-use and bound to that request, and an
existing per-action project can be authorized afterwards without being recreated.
"""
import asyncio
import sys
from types import SimpleNamespace

import pytest

from coworker.engine import ApprovalOutcome
from test_assistant_runtime import setup  # noqa: F401  (fixtures)
from test_assistant_project_tools import main, invoke, ARGS


@pytest.fixture
def routing_authority(monkeypatch):
    """Same stub the review suite uses: the OS-level sandbox is exercised by
    project_authority's own tests; here only the policy plumbing matters."""
    seen = []

    def configure(engine, **kwargs):
        seen.append(kwargs)

    monkeypatch.setitem(sys.modules, "coworker.project_authority",
                        SimpleNamespace(configure_project_authority=configure))
    return seen


def request(tool, **arguments):
    return SimpleNamespace(tool_name=tool, arguments=arguments, metadata=None)


def test_scope_grant_is_single_use_and_bound_to_its_request(setup, routing_authority):  # noqa: F811
    s = setup
    sid, _ = main(s)
    key = ARGS["request_key"]
    assert s.manager.approval_outcome("project_scope", request("delegate_project_task", request_key=key), sid) is ApprovalOutcome.ONCE
    assert s.manager.consume_project_scope_grant(sid, "delegate_project_task", key) == "project-local-trusted"
    # Spent once: a retry of the same call must ask again.
    assert s.manager.consume_project_scope_grant(sid, "delegate_project_task", key) is None
    # A second grant for the same key, spent under a different key or session, is not the same grant.
    assert s.manager.approval_outcome("project_scope", request("delegate_project_task", request_key=key), sid) is ApprovalOutcome.ONCE
    assert s.manager.consume_project_scope_grant(sid, "delegate_project_task", "some-other-key") is None
    assert s.manager.consume_project_scope_grant("another-session", "delegate_project_task", key) is None
    assert s.manager.consume_project_scope_grant(sid, "delegate_project_task", key) == "project-local-trusted"


def test_scope_grant_can_never_widen_another_tool(setup, routing_authority):  # noqa: F811
    s = setup
    sid, _ = main(s)
    decision = s.manager.approval_outcome("project_scope", request("run_shell", command="ls"), sid)
    assert decision is ApprovalOutcome.DENY
    assert s.manager.consume_project_scope_grant(sid, "run_shell", "") is None


def test_allow_once_overrides_a_broader_policy_in_the_call(setup, routing_authority):  # noqa: F811
    """The card's answer is the user's, so "Allow once" must not silently inherit
    project-local-trusted from the arguments the model chose."""
    s = setup
    sid, _ = main(s)
    key = ARGS["request_key"]
    decision = s.manager.approval_outcome(
        "once", request("delegate_project_task", request_key=key, execution_policy="project-local-trusted"), sid)
    assert decision is ApprovalOutcome.ONCE
    assert s.manager.consume_project_scope_grant(sid, "delegate_project_task", key) == "ask"


def test_card_scope_answer_authorizes_the_real_delegation(setup, routing_authority):  # noqa: F811
    s = setup
    sid, engine = main(s)
    key = ARGS["request_key"]
    async def go():
        # Exactly what the running server does when the user clicks "Authorize this project".
        assert s.manager.approval_outcome(
            "project_scope", request("delegate_project_task", request_key=key), sid) is ApprovalOutcome.ONCE
        return await invoke(s, engine, "delegate_project_task", dict(ARGS))
    out = asyncio.run(go())
    assert out["project"]["execution_policy"] == "project-local-trusted"


def test_grant_endpoint_authorizes_an_existing_per_action_project(setup, routing_authority):  # noqa: F811
    from test_assistant_phone_contact import client
    s = setup
    _, engine = main(s)
    async def go():
        out = await invoke(s, engine, "delegate_project_task", dict(ARGS))
        await _settle(s)
        return out["project"]["project_id"]
    pid = asyncio.run(go())
    api = client(s)
    assert api.get("/v1/super-assistant/project-authorities").json()["projects"][0]["execution_policy"] == "ask"
    denied = api.post(f"/v1/super-assistant/project-authorities/{pid}/grant", json={"context": "not-owner"})
    assert denied.status_code == 409
    granted = api.post(f"/v1/super-assistant/project-authorities/{pid}/grant", json={"context": s.ctx})
    assert granted.status_code == 200, granted.text
    assert granted.json()["execution_policy"] == "project-local-trusted"
    row = api.get("/v1/super-assistant/project-authorities").json()["projects"][0]
    assert row["execution_policy"] == "project-local-trusted" and row["can_revoke"]


async def _settle(s):
    for _ in range(400):
        for item in s.manager.inbox.pending():
            if item.kind == "approval":
                await s.manager.resolve_inbox(item.id, "allow", via="in_app")
        if not s.manager.assistant_project_runtime.jobs:
            return
        await asyncio.sleep(.01)
    raise AssertionError("project did not settle")
