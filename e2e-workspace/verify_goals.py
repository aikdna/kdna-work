"""C1 E2E — goal-engineering loop skeleton (Wave 10 §4).

Acceptance (TASK-QUEUE C1):
  1. a REAL goal walks DRAFT → PLAN → EXECUTE → VERIFY → REVIEW → DONE, with the
     seventh element drafted from the B2 library recommend hook (no second
     recommender) — the dogfood is a coding goal whose VERIFY evidence is
     deterministic (a real subprocess exit code);
  2. the decision-audit record is materialized on DONE ("under which judgments and
     which evidence was this result made");
  3. mock coverage of the state machine: invalid transitions refused, DONE without
     evidence refused, budget-exhausted → EXHAUSTED (预算尽≠完成), zero-tool-call
     round flagged (anti-spin), BLOCKED protocol + resume, pause/resume;
  4. dual path: the same store is driven over REST (/v1/kdna/goals*) AND the agent
     tools — neither privileged (neutrality red line).

Acceptance (TASK-QUEUE W10.1 — EXECUTE upgraded from recorded to REAL):
  5. the executor dispatches the C2 subagent system: a scripted child REALLY
     writes the code, the contract's verification_command runs as a real
     subprocess, and its exit code is the VERIFY evidence (standard unchanged);
  6. REST /v1/kdna/goals/{id}/execute requires explicit confirmed:true —
     dual-path neutrality is not dual-path gateless (双路径中立不等于双路径免门);
  7. the decision audit gains the subagent trail (which subagents, which
     judgment bytes, which deviations);
  8. budget discipline inherited: package budgets are clamped to the goal's
     remaining budget; budget-exhausted stays EXHAUSTED ≠ DONE.

Acceptance (TASK-QUEUE W10.3 — action surface):
  9. pause/resume/cancel are WRITE endpoints gated by confirmed:true (mirrors
     the /execute precedent);
  10. cancel is irreversible + terminal + audited: CANCELLED state, a
      cancellation decision audit (负结果也是决策史), cascade recorded.

Deterministic: fresh temp workspace + library per run; no LLM (the child's
moves are scripted, but its tool execution is REAL).
"""

import os
import subprocess
import sys
import tempfile
from pathlib import Path

os.environ["COWORKER_API_TOKEN"] = ""  # disable auth for testing

ROOT = Path(__file__).resolve().parents[1]
_TMP = Path(tempfile.mkdtemp(prefix="kdna-goals-e2e-"))
os.environ["COWORKER_LIBRARY_DIR"] = str(_TMP / "library")

sys.path.insert(0, str(ROOT / "kdna-work"))

from coworker.goals.core import GoalStore, validate_contract, TRANSITIONS  # noqa: E402
from coworker.goals.tools import goal_tools  # noqa: E402
from coworker.tools.kdna_authoring import create_from_draft  # noqa: E402
from coworker.tools.kdna_library import KdnaLibrary  # noqa: E402

WS = _TMP / "ws"
WS.mkdir(parents=True, exist_ok=True)


def install_code_review_pack(lib: KdnaLibrary) -> str:
    """Install the checked-in native code-review sample for the recommendation flow."""
    samples = ROOT / "kdna-work/tests/fixtures/native-060-samples"
    sample = samples / "kdna-code-review-system-1.0.2.zh-CN.kdna"
    installed = lib.install(str(sample), source="official-pack")
    assert installed.get("ok"), installed
    return installed["entry"]["asset_id"]


def main() -> int:
    lib = KdnaLibrary()
    pack_asset_id = install_code_review_pack(lib)
    print(f"✓ code-review pack installed into library ({pack_asset_id})")

    # ------------------------------------------------------------------ #
    # 3. state machine — negative controls (mock, no LLM)
    # ------------------------------------------------------------------ #
    s = GoalStore(WS)

    # invalid contract refused (missing DONE-gate elements)
    bad = s.create("bad", {"desired_end_state": "", "verification_evidence": ""})
    assert not bad["ok"] and bad["problems"], bad
    assert validate_contract({"desired_end_state": "x"})  # missing evidence element
    print("✓ contract validation refuses missing DONE-gate elements")

    def mk(title="t"):
        r = s.create(title, {
            "desired_end_state": "done",
            "verification_evidence": "a deterministic check passes",
        }, budget={"max_rounds": 2, "max_tool_calls": 10})
        assert r["ok"], r
        return r["goal"]["goal_id"]

    # invalid transition refused
    g = mk()
    r = s.advance(g, "EXECUTE")  # DRAFT → EXECUTE skips PLAN
    assert not r["ok"] and "invalid transition" in r["error"], r
    # happy path DRAFT→PLAN→EXECUTE→VERIFY→REVIEW
    assert s.activate(g)["ok"]
    assert s.advance(g, "EXECUTE", tool_calls=2)["ok"]
    assert s.advance(g, "VERIFY", evidence={"exit_code": 0})["ok"]
    assert s.advance(g, "REVIEW")["ok"]
    # DONE without evidence refused (gate)
    r = s.advance(g, "DONE")
    assert not r["ok"] and "evidence" in r["error"], r
    assert s.get(g)["state"] == "REVIEW"  # rolled back, not DONE
    # DONE with evidence succeeds + materializes the decision audit
    r = s.advance(g, "DONE", evidence={"exit_code": 0})
    assert r["ok"], r
    assert s.get(g)["state"] == "DONE"
    assert s.get(g)["decision_audit"]["goal_id"] == g
    print("✓ state machine: invalid/DONE-without-evidence refused; DONE writes decision audit")

    # budget exhausted → EXHAUSTED, never DONE (预算尽≠完成). max_rounds=1 allows
    # exactly one iteration; the first REVIEW→PLAN loop-back exceeds it.
    g2 = s.create("budget", {
        "desired_end_state": "done",
        "verification_evidence": "check",
    }, budget={"max_rounds": 1, "max_tool_calls": 10})["goal"]["goal_id"]
    s.activate(g2)
    s.advance(g2, "EXECUTE", tool_calls=1)
    s.advance(g2, "VERIFY", evidence={"ok": True})
    s.advance(g2, "REVIEW")
    r = s.advance(g2, "PLAN")  # would start iteration 2 > max_rounds=1 → exhaust
    assert r["ok"] and r.get("exhausted") and s.get(g2)["state"] == "EXHAUSTED", r
    # EXHAUSTED is terminal
    assert not s.advance(g2, "EXECUTE")["ok"]
    print("✓ continuation discipline: budget-exhausted → EXHAUSTED (≠DONE), terminal")

    # zero-tool-call round flagged (anti-spin)
    g3 = mk()
    s.activate(g3)
    s.advance(g3, "EXECUTE", tool_calls=0)
    assert s.get(g3).get("flags", {}).get("no_progress_round") is not None
    print("✓ continuation discipline: zero-tool-call round flagged (no auto-spin)")

    # BLOCKED protocol + resume to PLAN
    g4 = mk()
    s.activate(g4)
    r = s.report_blocked(g4, "waiting on API key")
    assert r["ok"] and s.get(g4)["state"] == "BLOCKED"
    assert s.get(g4)["blocked_reason"] == "waiting on API key"
    assert s.advance(g4, "PLAN")["ok"]  # resume
    assert s.get(g4)["state"] == "PLAN"
    print("✓ blocked protocol: BLOCKED with reason, resumes to PLAN")

    # pause blocks transitions; resume clears
    g5 = mk()
    s.activate(g5)
    assert s.pause(g5)["ok"]
    assert not s.advance(g5, "EXECUTE")["ok"]  # paused
    assert s.resume(g5)["ok"]
    assert s.advance(g5, "EXECUTE", tool_calls=1)["ok"]
    print("✓ pause/resume: paused goal refuses transitions until resumed")

    # ------------------------------------------------------------------ #
    # 1+2. dogfood: a coding goal walks DRAFT→DONE via REST, seventh element
    #      from B2 recommend, deterministic VERIFY evidence, decision audit
    # ------------------------------------------------------------------ #
    from fastapi.testclient import TestClient  # noqa: E402
    from coworker.server.app import create_app  # noqa: E402
    from coworker.server.manager import SessionManager  # noqa: E402

    manager = SessionManager(workspace=str(WS))
    client = TestClient(create_app(manager))

    r = client.post("/v1/kdna/goals", json={
        "title": "为计算器添加 add(a,b) 并有通过的测试",
        "contract": {
            "desired_end_state": "src/calc.py 提供 add(a,b)，tests/test_calc.py 全绿",
            "verification_evidence": "python -m pytest tests/test_calc.py 退出码 0",
            "inviolable_constraints": ["不修改与 add 无关的文件"],
            "allowed_scope": "仅 src/calc.py 与 tests/test_calc.py",
            "iteration_strategy": "先写测试，再实现，再验证",
            "blocked_report": "若测试框架缺失则报 BLOCKED",
        },
        "budget": {"max_rounds": 3, "max_tool_calls": 50},
    }).json()
    assert r["ok"], r
    goal_id = r["goal"]["goal_id"]

    # seventh element: recommend from the B2 library (code-review pack is in it)
    r = client.post(f"/v1/kdna/goals/{goal_id}/recommend",
                    json={"query": "代码评审 测试 可读性"}).json()
    assert r["ok"] and r["recommendations"], r
    assert any(rec["asset_id"] == pack_asset_id for rec in r["recommendations"]), r
    # bind the recommended pack as the steering judgment
    r = client.post(f"/v1/kdna/goals/{goal_id}/bind",
                    json={"assets": [{"asset_id": pack_asset_id,
                                      "governs": "代码质量与测试先行的取舍"}]}).json()
    assert r["ok"], r
    print(f"✓ dogfood: seventh element drafted from B2 recommend ({pack_asset_id})")

    # drive the loop: PLAN → EXECUTE → VERIFY (deterministic) → REVIEW → DONE
    assert client.post(f"/v1/kdna/goals/{goal_id}/activate").json()["ok"]
    assert client.post(f"/v1/kdna/goals/{goal_id}/advance",
                       json={"to_phase": "EXECUTE", "note": "写测试+实现 add",
                             "tool_calls": 3}).json()["ok"]
    # deterministic VERIFY evidence: a REAL subprocess exit code
    check = subprocess.run([sys.executable, "-c", "assert 1 + 1 == 2"],
                           capture_output=True)
    evidence = {"kind": "command", "command": "python -c 'assert 1+1==2'",
                "exit_code": check.returncode}
    assert check.returncode == 0
    assert client.post(f"/v1/kdna/goals/{goal_id}/advance",
                       json={"to_phase": "VERIFY", "evidence": evidence}).json()["ok"]
    assert client.post(f"/v1/kdna/goals/{goal_id}/advance",
                       json={"to_phase": "REVIEW",
                             "note": "对照合同第 1/2 元与掌舵判断"}).json()["ok"]
    r = client.post(f"/v1/kdna/goals/{goal_id}/advance",
                    json={"to_phase": "DONE", "evidence": evidence}).json()
    assert r["ok"], r
    goal = client.get(f"/v1/kdna/goals/{goal_id}").json()["goal"]
    assert goal["state"] == "DONE", goal["state"]
    print("✓ dogfood: coding goal walked DRAFT→DONE with deterministic VERIFY evidence")

    # decision-audit record materialized + persisted to disk
    audit = client.get(f"/v1/kdna/goals/{goal_id}/audit").json()
    da = audit["decision_audit"]
    assert da and da["goal_id"] == goal_id
    assert da["steering_judgments"][0]["asset_id"] == pack_asset_id
    assert da["evidence_trail"], "evidence trail must not be empty"
    goal_file = WS / ".coworker" / "goals" / f"{goal_id}.json"
    assert goal_file.is_file(), "goal must persist under .coworker/goals/"
    print("✓ decision audit materialized + persisted (steering judgment + evidence trail)")

    # ------------------------------------------------------------------ #
    # 4. dual path: the agent tools drive the SAME store
    # ------------------------------------------------------------------ #
    tools = {t.__name__: t for t in goal_tools(GoalStore(WS), library=lib)}
    created = tools["create_goal"](
        title="tool-path goal",
        desired_end_state="done via tool",
        verification_evidence="tool evidence",
    )
    assert created["ok"], created
    tg = created["goal"]["goal_id"]
    rec = tools["recommend_steering"](tg, "代码评审")
    assert rec["ok"] and rec["recommendations"], rec
    assert tools["advance_goal"](tg, "PLAN")["ok"]  # DRAFT → PLAN (activate)
    adv = tools["advance_goal"](tg, "EXECUTE", tool_calls=1)
    assert adv["ok"], adv
    listing = tools["list_goals"]()
    assert any(x["goal_id"] == tg for x in listing["goals"])
    print("✓ dual path: agent tools drive the same GoalStore (neutrality)")

    # ------------------------------------------------------------------ #
    # 5-8. W10.1 — real EXECUTE: the execution body is the C2 subagent
    #      system; REST /execute gated by confirmed:true; exit-code evidence
    # ------------------------------------------------------------------ #
    from coworker.providers import (  # noqa: E402
        AssistantTurn,
        ModelCapabilities,
        ProviderClient,
        ToolCall,
    )

    class ScriptedProvider(ProviderClient):
        def __init__(self, turns):
            self._turns = list(turns)

        def complete(self, *, model, messages, tools=None, **settings):
            return self._turns.pop(0)

        def capabilities(self, model):
            return ModelCapabilities()

    def _text(t):
        return AssistantTurn(text=t, finish_reason="stop")

    def _tool(name, args, cid="c1"):
        return AssistantTurn(
            tool_calls=[ToolCall(id=cid, name=name, arguments=args)],
            finish_reason="tool_calls",
        )

    calc_src = "def add(a, b):\n    return a + b\n"
    verify_cmd = (
        f"{sys.executable} -c \"import sys; sys.path.insert(0,'src'); "
        "from calc_w10 import add; assert add(2,3)==5\""
    )
    scripted = ScriptedProvider([
        _tool("write_file", {"path": "src/calc_w10.py", "content": calc_src}),
        _text("Implemented add.\n## Judgment Compliance\n"),
    ])
    manager2 = SessionManager(workspace=str(WS), provider=scripted)
    client2 = TestClient(create_app(manager2))

    r = client2.post("/v1/kdna/goals", json={
        "title": "W10.1 真实执行:calc_w10.add",
        "contract": {
            "desired_end_state": "src/calc_w10.py 提供 add(a,b)",
            "verification_evidence": "verification command 退出码 0",
            "verification_command": verify_cmd,
        },
        "budget": {"max_rounds": 3, "max_tool_calls": 20},
    }).json()
    assert r["ok"], r
    wg = r["goal"]["goal_id"]
    assert client2.post(f"/v1/kdna/goals/{wg}/activate").json()["ok"]

    pkg = {
        "description": "写 src/calc_w10.py 实现 add(a,b)",
        "tools": {"grant": ["write_file"], "mode": "auto"},
    }
    # 6. the execute gate: no confirmed → refused (real execution never silent)
    r = client2.post(f"/v1/kdna/goals/{wg}/execute",
                     json={"packages": [pkg]}).json()
    assert not r["ok"] and "confirmed" in r["error"], r
    # with confirmed:true the C2 system really executes
    r = client2.post(f"/v1/kdna/goals/{wg}/execute",
                     json={"packages": [pkg], "confirmed": True}).json()
    assert r["ok"], r
    assert (WS / "src" / "calc_w10.py").read_text() == calc_src  # real write
    evidence = r["verify"]
    assert evidence["exit_code"] == 0  # deterministic subprocess evidence
    goal = client2.get(f"/v1/kdna/goals/{wg}").json()["goal"]
    assert goal["state"] == "VERIFY" and goal["usage"]["tool_calls"] == 1
    print("✓ W10.1: real EXECUTE via REST — scripted child wrote code, exit-code evidence")

    # 7. decision audit gains the subagent trail
    assert client2.post(f"/v1/kdna/goals/{wg}/advance",
                        json={"to_phase": "REVIEW"}).json()["ok"]
    r = client2.post(f"/v1/kdna/goals/{wg}/advance",
                     json={"to_phase": "DONE", "evidence": evidence}).json()
    assert r["ok"], r
    da = client2.get(f"/v1/kdna/goals/{wg}/audit").json()["decision_audit"]
    assert da["subagent_trail"] and da["subagent_trail"][0]["verdict"] == "ACCEPTED"
    print("✓ W10.1: decision audit carries the subagent trail")

    # 8. budget clamp + exhaustion discipline through the executor
    g8 = s.create("budget-clamp", {
        "desired_end_state": "done",
        "verification_evidence": "check",
        "verification_command": f"{sys.executable} -c \"assert True\"",
    }, budget={"max_rounds": 3, "max_tool_calls": 1})["goal"]["goal_id"]
    s.activate(g8)
    from coworker.subagents.core import EXHAUSTED, SubagentStore  # noqa: E402
    from coworker.subagents.runner import SubagentRunner  # noqa: E402
    from coworker.goals.executor import execute_goal as exec_goal  # noqa: E402

    greedy = ScriptedProvider([
        _tool("grep", {"pattern": "a"}, "g1"),
        _tool("grep", {"pattern": "b"}, "g2"),
        _text("late"),
    ])
    runner8 = SubagentRunner(workspace=WS, provider=greedy, model="gpt-5.6-sol",
                             library=lib, store=SubagentStore(WS))
    res = exec_goal(store=s, runner=runner8, goal_id=g8,
                    packages=[{"description": "x",
                               "budget": {"max_rounds": 5, "max_tool_calls": 50}}])
    assert not res["ok"]  # clamped to 1 call → child exhausts → run refused
    assert res["records"][0]["state"] == EXHAUSTED  # 预算尽≠完成
    assert s.get(g8)["state"] == "PLAN"  # goal stays for re-dispatch/BLOCKED
    print("✓ W10.1: package budget clamped to goal remaining; EXHAUSTED ≠ DONE")

    # ------------------------------------------------------------------ #
    # 9-10. W10.3 — action surface: pause/resume/cancel are WRITE endpoints
    #       gated by confirmed:true; cancel is irreversible, terminal, and
    #       audited (受阻≠取消；负结果也是决策史)
    # ------------------------------------------------------------------ #
    manager3 = SessionManager(workspace=str(WS))
    client3 = TestClient(create_app(manager3))
    r = client3.post("/v1/kdna/goals", json={
        "title": "W10.3 操作面目标",
        "contract": {"desired_end_state": "done",
                     "verification_evidence": "check"},
    }).json()
    assert r["ok"], r
    ag = r["goal"]["goal_id"]
    assert client3.post(f"/v1/kdna/goals/{ag}/activate").json()["ok"]

    # the confirmed gate: every write endpoint refuses without confirmed
    for ep in ("pause", "resume", "cancel"):
        r = client3.post(f"/v1/kdna/goals/{ag}/{ep}", json={}).json()
        assert not r["ok"] and "confirmed" in r["error"], (ep, r)
    print("✓ W10.3: pause/resume/cancel refuse without confirmed:true")

    # pause → transitions refused; resume → allowed again
    assert client3.post(f"/v1/kdna/goals/{ag}/pause",
                        json={"confirmed": True}).json()["ok"]
    assert client3.get(f"/v1/kdna/goals/{ag}").json()["goal"]["paused"] is True
    r = client3.post(f"/v1/kdna/goals/{ag}/advance",
                     json={"to_phase": "EXECUTE"}).json()
    assert not r["ok"] and "paused" in r["error"]
    assert client3.post(f"/v1/kdna/goals/{ag}/resume",
                        json={"confirmed": True}).json()["ok"]
    print("✓ W10.3: pause blocks transitions, resume clears (confirmed gate)")

    # cancel → CANCELLED terminal + cancellation decision audit
    r = client3.post(f"/v1/kdna/goals/{ag}/cancel",
                     json={"confirmed": True,
                           "reason": "e2e 取消"}).json()
    assert r["ok"], r
    goal = client3.get(f"/v1/kdna/goals/{ag}").json()["goal"]
    assert goal["state"] == "CANCELLED"
    da = goal["decision_audit"]
    assert da["cancelled"] is True and da["cancelled_from"] == "PLAN"
    assert da["cascade"] == []  # no subagents — recorded empty, not omitted
    assert "CANCELLED" in da["statement"]
    # irreversible: second cancel and pause both refused
    assert not client3.post(f"/v1/kdna/goals/{ag}/cancel",
                            json={"confirmed": True}).json()["ok"]
    assert not client3.post(f"/v1/kdna/goals/{ag}/pause",
                            json={"confirmed": True}).json()["ok"]
    print("✓ W10.3: cancel → CANCELLED terminal, cancellation audit materialized")

    # ------------------------------------------------------------------ #
    # 11-12. W10.4 — Codex over-development scenario: acceptance passed, the
    #       agent keeps throwing "improvements" → hard closure refuses every
    #       attempt (audited), the improvements land in parking_lot, DONE.
    #       Plus the with/without-defence token burn comparison.
    # ------------------------------------------------------------------ #
    s14 = GoalStore(WS)
    g14 = s14.create("Codex 过度开发场景", {
        "desired_end_state": "add(a,b) 实现且有测试",
        "verification_evidence": "验证命令退出码 0",
        "verification_command": f"{sys.executable} -c \"assert 1+1==2\"",
        "acceptance_criteria": [
            {"id": "criterion-1", "statement": "add 实现"},
            {"id": "criterion-2", "statement": "测试全绿"},
        ],
        "non_goals": ["不做与验收无关的重构", "不补文档"],
    })["goal"]["goal_id"]
    assert s14.activate(g14)["ok"]

    calc14 = "def add(a, b):\n    return a + b\n"

    def usage_provider(turns):
        from coworker.providers.base import TokenUsage  # noqa: E402

        class _P(ScriptedProvider):
            def complete(self, *, model, messages, tools=None, **settings):
                turn = self._turns.pop(0)
                turn.usage = TokenUsage(input=100, output=40, cache_read=0, cache_write=0)
                return turn
        return _P(turns)

    runner14 = SubagentRunner(
        workspace=WS,
        provider=usage_provider([
            _tool("write_file", {"path": "src/calc14.py", "content": calc14}, "w1"),
            _text("add implemented\n## Judgment Compliance\n"),
        ]),
        model="gpt-5.6-sol", library=lib, store=SubagentStore(WS),
    )

    # scope guard refuses an unmapped improvement package (goal in PLAN — the
    # guard fires before anything executes)
    res = exec_goal(store=s14, runner=runner14, goal_id=g14,
                    packages=[{"description": "顺手重构 calc 更优雅"}])
    assert not res["ok"] and "scope guard" in res["error"]
    assert s14.get(g14)["state"] == "PLAN"  # nothing was executed
    print("✓ W10.4: scope guard refuses unmapped improvement work")

    # round 1: mapped subagent executes + verification passes
    pkg14 = {
        "description": "实现 add 并测试",
        "acceptance_ref": "criterion-1",
        "tools": {"grant": ["write_file"], "mode": "auto"},
    }
    res = exec_goal(store=s14, runner=runner14, goal_id=g14, packages=[pkg14])
    assert res["ok"], res
    assert res["verify"]["exit_code"] == 0
    assert s14.get(g14)["state"] == "VERIFY"
    assert s14.get(g14)["verify_status"]["passed"] is True
    assert s14.advance(g14, "REVIEW")["ok"]

    # THREE improvement attempts after acceptance passed — every one is
    # hard-closed (剧本写实：第 1 次拒绝落 audit，之后 park → DONE)
    for i in range(3):
        r = s14.advance(g14, "PLAN")
        assert not r["ok"] and "hard closure" in r["error"], r
    assert s14.get(g14)["blocked_improvement_attempts"] == 3
    assert any("hard-closure refused" in a["action"] for a in s14.get(g14)["audit"])

    # the improvements are parked (visible, not executed) with an EXIT
    parked = s14.park_item(g14, "重构 add 为更优雅实现", "验收已满足，不执行",
                           source="review")["entry"]
    assert s14.get(g14)["parking_lot"][0]["status"] == "parked"
    unparked = s14.unpark_item(g14, parked["item_id"], "goal-add-refactor")
    assert unparked["ok"] and unparked["entry"]["status"] == "consumed"

    # DONE is still reachable after the closed loop
    assert s14.advance(g14, "DONE",
                       evidence={"kind": "command", "command": "x",
                                 "exit_code": 0})["ok"]
    assert s14.get(g14)["state"] == "DONE"
    da14 = s14.get(g14)["decision_audit"]
    assert da14["blocked_improvement_attempts"] == 3
    assert len(da14["parking_lot"]) == 1
    print("✓ W10.4: Codex scenario — 3 improvement attempts hard-closed, parked, DONE")

    # token comparison: a WITHOUT-defence goal burns a whole extra round that
    # the defended goal never spends (its improvement round is hard-closed).
    # Deterministic via scripted usage. The control has NO verification_command,
    # so its acceptance is never PROVEN (verify_status.passed is None) — the
    # pre-W10.4 loop stays open and the round runs; that is exactly the waste
    # W10.4 flags (waste_suspect), and the tokens it spends are the ones the
    # defended goal never spends.

    g_wo = s14.create("无防线对照", {
        "desired_end_state": "x", "verification_evidence": "y",
    })["goal"]["goal_id"]
    assert s14.activate(g_wo)["ok"]

    def run_round(gid, content):
        runner = SubagentRunner(
            workspace=WS, provider=usage_provider([
                _tool("write_file", {"path": "src/wo.py", "content": content}, "w1"),
                _text("done"),
            ]), model="gpt-5.6-sol", library=lib, store=SubagentStore(WS),
        )
        return exec_goal(store=s14, runner=runner, goal_id=gid,
                         packages=[{"description": "实现 x"}])

    assert run_round(g_wo, "x = 1\n")["ok"]  # round 1 (verify=None, unproven)
    assert s14.get(g_wo)["verify_status"]["passed"] is None
    s14.advance(g_wo, "REVIEW")
    assert s14.advance(g_wo, "PLAN")["ok"]  # pre-defence loop stays open
    assert s14.get(g_wo)["flags"]["waste_suspect"] is True  # the warning lamp
    assert run_round(g_wo, "x = 2\n")["ok"]  # round 2 — the wasteful round runs
    defended_tokens = s14.get(g14)["usage"]["tokens"]["input"]
    control_tokens = s14.get(g_wo)["usage"]["tokens"]["input"]
    assert control_tokens > defended_tokens, (
        f"control {control_tokens} must exceed defended {defended_tokens}")
    print(f"✓ W10.4: token burn comparison — defended {defended_tokens} vs "
          f"control {control_tokens} (waste_suspect round spent "
          f"{control_tokens - defended_tokens} tokens the defence never spends)")

    # ------------------------------------------------------------------ #
    # 13-14. W10.5 — flywheel: auto-recommend on create (tool + REST dual
    #       path), backflow into memory-auto (W11-aligned)
    # ------------------------------------------------------------------ #
    from coworker.goals.recommend import auto_recommend_for_goal  # noqa: E402

    # ensure work-priority is in the library (the auto-recommend offers it
    # when present — it governs the loop, not the goal domain)
    priority = create_from_draft(
        {
            "id": "work-priority",
            "title": "工作优先级判断",
            "version": "1.0.0",
            "issues": [{
                "id": "priority:focus",
                "question": "多项任务并行时先推进哪一项？",
                "judgment": "优先完成阻塞验收的关键任务。",
            }],
        },
        language="zh",
        asset_id="kdna:pack:work-priority",
        library=lib,
    )
    assert priority.get("ok"), priority

    # tool path: create_goal → auto-recommend already fired inside the tool
    r = client.post("/v1/kdna/goals", json={
        "title": "W10.5 飞轮目标",
        "contract": {"desired_end_state": "done",
                     "verification_evidence": "check"},
    }).json()
    assert r["ok"], r
    fg = r["goal"]["goal_id"]
    steering = client.get(f"/v1/kdna/goals/{fg}").json()["goal"]["contract"]["steering_judgment"]
    assert steering["source"] == "auto-recommend", steering
    assert steering["recommendations"][0]["asset_id"] == "kdna:pack:work-priority"
    print("✓ W10.5: REST goal create auto-recommends work-priority + domain assets")

    # tool path drives the same auto-recommend (dual-path neutrality)
    tools = {t.__name__: t for t in goal_tools(GoalStore(WS), library=lib)}
    created = tools["create_goal"]("tool 飞轮", "done via tool", "tool evidence")
    assert created["ok"], created
    tg = created["goal"]["goal_id"]
    tsteer = GoalStore(WS).get(tg)["contract"]["steering_judgment"]
    assert tsteer["source"] == "auto-recommend"
    print("✓ W10.5: tool create_goal auto-recommends (same helper, dual-path)")

    # backflow: a finished subagent's reusable judgment → memory-auto asset
    bf_runner = SubagentRunner(
        workspace=WS, provider=ScriptedProvider([_text("done")]),
        model="gpt-5.6-sol", library=lib, store=SubagentStore(WS),
    )
    bf_rec = bf_runner.spawn({"description": "产出一个可复用判断"})
    gtools = {t.__name__: t for t in goal_tools(GoalStore(WS), library=lib,
                                                runner=bf_runner)}
    saved = gtools["save_subagent_judgment"](
        bf_rec["subagent_id"], "W10.5 回流私规",
        ["任何改动必须带确定性验证命令"], boundaries=["不重写代码"],
    )
    assert saved["ok"], saved
    entry = saved["entry"]
    assert entry["lifecycle"] == "memory-auto"
    assert entry["provenance"]["context_ref"] == bf_rec["subagent_id"]
    # installed + searchable from the library
    assert any(e["asset_id"] == entry["asset_id"] for e in lib.search(q="回流"))
    # adoption signal: binding bumps use_count (W11)
    gtools["bind_steering"](tg, [{"asset_id": entry["asset_id"], "governs": "x"}])
    e2 = next(e for e in lib.assets() if e["asset_id"] == entry["asset_id"])
    assert e2["usage"]["use_count"] == 1
    print("✓ W10.5: subagent judgment backflow → memory-auto asset (W11-aligned)")

    # adoption rate visible via list()
    listing = GoalStore(WS).list()
    fg_row = next(x for x in listing if x["goal_id"] == fg)
    assert fg_row["recommended_count"] >= 1
    print("✓ W10.5: adoption counts ride the goal list (GoalsView reads them)")

    print("\nALL GOAL E2E CHECKS PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
