"""W10.1 goal executor tests — real EXECUTE over the C2 subagent system.

Deterministic: ScriptedProvider decides the child's moves, but tool execution
is REAL (the scripted child actually writes files), and the VERIFY evidence is
a real subprocess exit code.
"""

from __future__ import annotations

import sys

import pytest

from coworker.goals.core import GoalStore
from coworker.goals.executor import execute_goal
from coworker.providers import (
    AssistantTurn,
    ModelCapabilities,
    ProviderClient,
    ToolCall,
)
from coworker.subagents.core import ACCEPTED, COMPLETED, EXHAUSTED, SubagentStore
from coworker.subagents.runner import SubagentRunner


def _text_turn(text):
    return AssistantTurn(text=text, finish_reason="stop")


def _tool_turn(name, args, call_id="call_1"):
    return AssistantTurn(
        tool_calls=[ToolCall(id=call_id, name=name, arguments=args)],
        finish_reason="tool_calls",
    )


class ScriptedProvider(ProviderClient):
    def __init__(self, turns):
        self._turns = list(turns)

    def complete(self, *, model, messages, tools=None, **settings):
        return self._turns.pop(0)

    def capabilities(self, model):
        return ModelCapabilities()


CALC = "def add(a, b):\n    return a + b\n"
VERIFY = f"{sys.executable} -c \"import sys; sys.path.insert(0,'src'); from calc import add; assert add(2,3)==5\""


@pytest.fixture()
def env(tmp_path, offline_046_cli, official_060_samples):
    from coworker.tools.kdna_library import KdnaLibrary

    ws = tmp_path / "ws"
    ws.mkdir()
    store = GoalStore(ws)

    # a real Container 0.6.0 judgment library so dispatches can bind judgment compliance
    lib = KdnaLibrary(root=tmp_path / "library")
    sample = official_060_samples / "kdna-code-review-system-1.0.2.zh-CN.kdna"
    installed = lib.install(str(sample), source="official-exemplar", validator="native")
    assert installed.get("ok"), installed
    pack_asset_id = installed["entry"]["asset_id"]

    def make(budget=None, verify_command=VERIFY):
        r = store.create(
            "calc add",
            {
                "desired_end_state": "src/calc.py provides add(a,b)",
                "verification_evidence": "verification command exits 0",
                "verification_command": verify_command,
            },
            budget=budget or {"max_rounds": 3, "max_tool_calls": 20},
        )
        assert r["ok"], r
        return r["goal"]["goal_id"]

    def runner(provider):
        return SubagentRunner(
            workspace=ws, provider=provider, model="gpt-5.6-sol",
            library=lib, store=SubagentStore(ws),
        )

    return ws, store, make, runner, pack_asset_id


def _write_calc_turns():
    """A scripted child that REALLY writes the code, then reports."""
    return [
        _tool_turn("write_file", {"path": "src/calc.py", "content": CALC}, "c1"),
        _text_turn("Implemented add.\n## Judgment Compliance\n"),
    ]


def test_execute_real_run_to_verify_with_exit_code(env):
    ws, store, make, runner, _ = env
    g = make()
    assert store.activate(g)["ok"]  # DRAFT → PLAN

    result = execute_goal(
        store=store, runner=runner(ScriptedProvider(_write_calc_turns())),
        goal_id=g,
        packages=[{
            "description": "write src/calc.py with add(a,b)",
            "tools": {"grant": ["write_file"], "mode": "auto"},
        }],
    )
    assert result["ok"], result
    assert (ws / "src" / "calc.py").read_text() == CALC  # real execution
    assert result["verify"]["exit_code"] == 0  # deterministic evidence
    goal = store.get(g)
    assert goal["state"] == "VERIFY"
    assert goal["usage"]["tool_calls"] == 1  # the child's real tool call
    # the run is recorded for the decision audit
    assert goal["execution"]["runs"][0]["outcome"] == "accepted"

    # walk home: REVIEW → DONE keeps the evidence standard
    assert store.advance(g, "REVIEW")["ok"]
    done = store.advance(g, "DONE", evidence=result["verify"])
    assert done["ok"], done
    trail = store.get(g)["decision_audit"]["subagent_trail"]
    assert len(trail) == 1 and trail[0]["verdict"] == ACCEPTED


def test_execute_refuses_from_wrong_state(env):
    _, store, make, runner, _ = env
    g = make()  # still DRAFT
    result = execute_goal(
        store=store, runner=runner(ScriptedProvider([])), goal_id=g,
        packages=[{"description": "x"}],
    )
    assert not result["ok"] and "cannot execute from state DRAFT" in result["error"]


def test_execute_clamps_package_budget_to_goal_remaining(env):
    ws, store, make, runner, _ = env
    g = make(budget={"max_rounds": 3, "max_tool_calls": 1})
    assert store.activate(g)["ok"]
    # the child tries three tool calls but its budget is clamped to 1
    provider = ScriptedProvider([
        _tool_turn("grep", {"pattern": "a"}, "c1"),
        _tool_turn("grep", {"pattern": "b"}, "c2"),
        _text_turn("never reached"),
    ])
    result = execute_goal(
        store=store, runner=runner(provider), goal_id=g,
        packages=[{
            "description": "x",
            "budget": {"max_rounds": 5, "max_tool_calls": 50},  # clamped → 1
        }],
    )
    assert not result["ok"]  # subagent exhausted → run not accepted
    assert result["records"][0]["state"] == EXHAUSTED  # 预算尽≠完成
    assert store.get(g)["state"] == "PLAN"  # goal stays for re-dispatch/BLOCKED
    assert store.get(g)["execution"]["runs"][0]["outcome"] == "not-accepted"


def test_execute_budget_exhausted_before_dispatch(env):
    _, store, make, runner, _ = env
    g = make(budget={"max_rounds": 3, "max_tool_calls": 2})
    assert store.activate(g)["ok"]
    # burn the whole budget record-style first (exactly to the cap)
    assert store.advance(g, "EXECUTE", tool_calls=2)["ok"]
    assert store.advance(g, "VERIFY", evidence={"ok": True})["ok"]
    assert store.advance(g, "REVIEW")["ok"]
    assert store.advance(g, "PLAN")["ok"]  # iteration 2
    result = execute_goal(
        store=store, runner=runner(ScriptedProvider([])), goal_id=g,
        packages=[{"description": "x"}],
    )
    assert not result["ok"] and result.get("exhausted")
    assert store.get(g)["state"] == "EXHAUSTED"  # 预算尽≠完成, by the machine


def test_execute_rejected_then_redispatch(env):
    ws, store, make, runner, pack_asset_id = env
    g = make()
    assert store.activate(g)["ok"]

    bound = [{"asset_id": pack_asset_id, "governs": "代码质量取舍"}]

    # dispatch 1: the child deviates WITHOUT a citation → format gate rejects
    bad_report = (
        "Did it my way.\n## Judgment Compliance\n"
        f"- {pack_asset_id}: deviated I skipped the tests\n"
    )
    result = execute_goal(
        store=store, runner=runner(ScriptedProvider([_text_turn(bad_report)])),
        goal_id=g,
        packages=[{"description": "x", "judgment_compliance": bound}],
    )
    assert not result["ok"] and "not accepted" in result["error"]
    assert store.get(g)["state"] == "PLAN"  # no transition on failure

    # dispatch 2 (no second budget counter — same goal budget): the child
    # complies, citing the bound asset
    good_report = (
        "Implemented add.\n## Judgment Compliance\n"
        f"- {pack_asset_id}: compliant\n"
    )
    turns = _write_calc_turns()
    turns[-1] = _text_turn(good_report)
    result = execute_goal(
        store=store, runner=runner(ScriptedProvider(turns)),
        goal_id=g,
        packages=[{
            "description": "write src/calc.py with add(a,b)",
            "tools": {"grant": ["write_file"], "mode": "auto"},
            "judgment_compliance": bound,
        }],
    )
    assert result["ok"], result
    goal = store.get(g)
    assert goal["state"] == "VERIFY"
    assert len(goal["execution"]["runs"]) == 2  # both runs in the audit
    # the rejected run's compliance bytes are in the audit trail
    assert goal["execution"]["runs"][1]["subagents"][0]["compliance_assets"][0]["digest"]


def test_execute_redispatch_from_execute_accounts_at_verify(env):
    ws, store, make, runner, _ = env
    g = make()
    assert store.activate(g)["ok"]
    # record-style EXECUTE entry first (the main agent started doing it itself)
    assert store.advance(g, "EXECUTE", tool_calls=1)["ok"]

    result = execute_goal(
        store=store, runner=runner(ScriptedProvider(_write_calc_turns())),
        goal_id=g,
        packages=[{
            "description": "write src/calc.py with add(a,b)",
            "tools": {"grant": ["write_file"], "mode": "auto"},
        }],
    )
    assert result["ok"], result
    goal = store.get(g)
    assert goal["state"] == "VERIFY"
    assert goal["usage"]["tool_calls"] == 1 + 1  # record-style + real run


def test_execute_without_verify_command_keeps_evidence_standard(env):
    _, store, make, runner, _ = env
    g = make(verify_command=None)
    assert store.activate(g)["ok"]
    result = execute_goal(
        store=store,
        runner=runner(ScriptedProvider([_text_turn("done\n## Judgment Compliance\n")])),
        goal_id=g, packages=[{"description": "x"}],
    )
    assert result["ok"] and result["verify"] is None
    assert "DONE still requires evidence" in result["note"]
    assert store.get(g)["state"] == "VERIFY"
    # the DONE gate is unchanged: no evidence → no DONE
    store.advance(g, "REVIEW")
    refused = store.advance(g, "DONE")
    assert not refused["ok"] and "evidence" in refused["error"]


def test_execute_failing_verify_command_records_nonzero_exit(env):
    _, store, make, runner, _ = env
    g = make(verify_command=f"{sys.executable} -c \"assert False\"")
    assert store.activate(g)["ok"]
    result = execute_goal(
        store=store, runner=runner(ScriptedProvider(_write_calc_turns())),
        goal_id=g,
        packages=[{
            "description": "write src/calc.py with add(a,b)",
            "tools": {"grant": ["write_file"], "mode": "auto"},
        }],
    )
    assert result["ok"]  # the run itself was accepted…
    assert result["verify"]["exit_code"] == 1  # …but the evidence says NO
    assert store.get(g)["state"] == "VERIFY"
    usage = store.get(g)["usage"]
    assert store.advance(g, "REVIEW")["ok"]
    for evidence in ("looks done", result["verify"]):
        assert not store.advance(g, "DONE", evidence=evidence)["ok"]
    reopened = GoalStore(store.workspace).get(g)
    assert reopened["state"] == "REVIEW"
    assert reopened["verify_status"]["passed"] is False
    assert reopened["usage"] == usage
    assert not reopened.get("decision_audit")
    assert not any(row["phase"] == "DONE" for row in reopened["timeline"])
    assert not any(row["phase"] == "DONE" for row in reopened["audit"])


# --------------------------------------------------------------------------- #
# W10.4 — scope guard: every package must reference an acceptance criterion
# --------------------------------------------------------------------------- #

def test_scope_guard_refuses_unmapped_packages(env):
    ws, store, make, runner, _ = env
    from coworker.goals.core import GoalStore as GS

    s = GS(ws)
    r = s.create("scope", {
        "desired_end_state": "done",
        "verification_evidence": "check",
        "acceptance_criteria": [
            {"id": "criterion-1", "statement": "add works"},
            {"id": "criterion-2", "statement": "tests green"},
        ],
        "verification_command": f"{sys.executable} -c \"assert True\"",
    })
    assert r["ok"], r
    g = r["goal"]["goal_id"]
    s.activate(g)

    # a package that references no criterion → the whole round is refused
    result = execute_goal(
        store=s, runner=runner(ScriptedProvider([_text_turn("done")])),
        goal_id=g, packages=[{"description": "x"}],
    )
    assert not result["ok"] and "scope guard" in result["error"]
    assert result["unmapped"][0]["acceptance_ref"] is None
    assert s.get(g)["state"] == "PLAN"  # nothing was executed

    # a package with an invalid ref → refused, listing the known criteria
    result = execute_goal(
        store=s, runner=runner(ScriptedProvider([_text_turn("done")])),
        goal_id=g, packages=[{"description": "x", "acceptance_ref": "criterion-9"}],
    )
    assert not result["ok"] and "scope guard" in result["error"]
    assert "criterion-1" in result["unmapped"][0]["known_criteria"]

    # a mapped package passes the guard (and runs)
    result = execute_goal(
        store=s, runner=runner(ScriptedProvider([_text_turn("done")])),
        goal_id=g,
        packages=[{"description": "x", "acceptance_ref": "criterion-1"}],
    )
    assert result["ok"], result


def test_scope_guard_skipped_for_legacy_goals_without_criteria(env):
    ws, store, make, runner, _ = env
    from coworker.goals.core import GoalStore as GS

    s = GS(ws)
    g = make(verify_command=f"{sys.executable} -c \"assert True\"")
    assert store.activate(g)["ok"]
    # no acceptance_criteria → legacy behavior, no enforcement
    result = execute_goal(
        store=s, runner=runner(ScriptedProvider([_text_turn("done")])),
        goal_id=g, packages=[{"description": "x"}],
    )
    assert result["ok"], result
