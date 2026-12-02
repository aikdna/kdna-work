"""W10.6 — lifecycle hooks: DSL schema, fail-closed matrix, audit, wiring."""

from __future__ import annotations

import json

from coworker.hooks import (
    GATE_POINTS,
    OBSERVE_POINTS,
    HookRegistry,
    rule_matches,
    validate_rule,
)


def _rule(hook_point="pre_tool_call", **over):
    base = {
        "hook_point": hook_point,
        "name": "test-rule",
        "when": {"tool": "write_file"},
        "action": "block" if hook_point in GATE_POINTS else "mark",
        "reason": "test reason",
    }
    base.update(over)
    return base


# --------------------------------------------------------------------------- #
# DSL schema (硬要求 1: 非法规则拒绝)
# --------------------------------------------------------------------------- #

def test_schema_refuses_unknown_hook_point():
    problems = validate_rule(_rule(hook_point="bogus"))
    assert any("hook_point" in p for p in problems)


def test_schema_refuses_judgment_refs_on_hook():
    """划界红线: a hook that cites judgment assets is refused at registration —
    hooks execute machine rules, compliance gates execute judgment."""
    problems = validate_rule(_rule(judgment_refs=["kdna:a"]))
    assert any("judgment_refs" in p for p in problems)


def test_schema_enforces_action_by_point_kind():
    # gate points take block only
    assert any("gate point" in p for p in
               validate_rule(_rule("pre_tool_call", action="mark")))
    # observe points take mark only
    assert any("observe point" in p for p in
               validate_rule(_rule("post_tool_call", action="block")))


def test_schema_refuses_unknown_condition_and_bad_regex():
    assert any("unknown condition" in p for p in
               validate_rule(_rule(when={"bogus_op": "x"})))
    assert any("invalid regex" in p for p in validate_rule(
        _rule("post_tool_call", when={"field_matches": {"arguments.path": "(unclosed"}})))


def test_schema_requires_reason_and_when():
    assert any("reason" in p for p in validate_rule(_rule(reason="")))
    assert any("when" in p for p in validate_rule(_rule(when={})))


# --------------------------------------------------------------------------- #
# deterministic matching
# --------------------------------------------------------------------------- #

def test_rule_matching_and_semantics():
    ev = {"tool": "write_file", "arguments": {"path": "src/a.py"}}
    assert rule_matches({"when": {"tool": "write_file", "path_prefix": "src/"}}, ev)
    assert not rule_matches({"when": {"path_prefix_not": "src/"}}, ev)
    assert rule_matches({"when": {"field": {"arguments.path": "src/a.py"}}}, ev)
    assert rule_matches({"when": {"field_matches": {"arguments.path": r"\.py$"}}}, ev)
    # AND: one failing condition fails the rule
    assert not rule_matches({"when": {"tool": "write_file", "path_prefix": "lib/"}}, ev)


def test_state_conditions():
    ev = {"from_state": "REVIEW", "to_state": "PLAN"}
    assert rule_matches({"when": {"state_from": "REVIEW", "state_to": "PLAN"}}, ev)
    assert not rule_matches({"when": {"state_to": "DONE"}}, ev)


# --------------------------------------------------------------------------- #
# registry execution + fail-closed per point
# --------------------------------------------------------------------------- #

def test_gate_point_block_and_observe_point_mark(tmp_path):
    r = HookRegistry()
    r.bind_workspace(tmp_path)
    r.register(_rule("pre_tool_call", name="no-outside",
                     when={"tool": "write_file", "path_prefix_not": "src/"}))
    blocked = r.run("pre_tool_call", {"tool": "write_file", "arguments": {"path": "evil.py"}})
    assert blocked.action == "block" and blocked.rule["name"] == "no-outside"
    allowed = r.run("pre_tool_call", {"tool": "write_file", "arguments": {"path": "src/good.py"}})
    assert allowed.action == "allow"

    r.register(_rule("post_tool_call", name="observe-all", when={"tool": "grep"}))
    marked = r.run("post_tool_call", {"tool": "grep", "arguments": {}, "result": {}})
    assert marked.action == "mark"
    passed = r.run("post_tool_call", {"tool": "other", "arguments": {}, "result": {}})
    assert passed.action == "allow"


def _inject_broken(registry, hook_point):
    class Boom:
        def items(self):
            raise RuntimeError("bad rule impl")

    registry._rules.setdefault(hook_point, []).append({
        "hook_point": hook_point, "name": "boom",
        "when": Boom(), "action": "block" if hook_point in GATE_POINTS else "mark",
        "reason": "x",
    })


def test_fail_closed_gate_point_error_blocks_with_hook_error(tmp_path):
    for point in sorted(GATE_POINTS):
        r = HookRegistry()
        r.bind_workspace(tmp_path / point)
        _inject_broken(r, point)
        res = r.run(point, {"tool": "t", "arguments": {}, "result": {},
                            "goal_id": "g", "from_state": "PLAN", "to_state": "EXECUTE",
                            "subagent_id": "s", "package": {}, "verdict": "A"})
        # 破坏性/授权性点: 钩子失败 = 拦截, hook_error 显式标注 (硬要求 1)
        assert res.action == "block" and res.hook_error, (point, res.as_dict())


def test_fail_closed_observe_point_error_marks(tmp_path):
    for point in sorted(OBSERVE_POINTS):
        r = HookRegistry()
        r.bind_workspace(tmp_path / point)
        _inject_broken(r, point)
        res = r.run(point, {"tool": "t", "arguments": {}, "result": {},
                            "subagent_id": "s", "verdict": "A", "reason": "r"})
        # 观察性/结果性点: 钩子失败 = 放行 + 标记 (结果已产生，拦截无意义)
        assert res.action == "mark" and res.hook_error, (point, res.as_dict())


def test_no_rules_passes(tmp_path):
    r = HookRegistry()
    r.bind_workspace(tmp_path)
    for point in list(GATE_POINTS) + list(OBSERVE_POINTS):
        assert r.run(point, {"tool": "t", "arguments": {}, "result": {}}).action == "allow"


# --------------------------------------------------------------------------- #
# audit + workspace load (硬要求 2: 加载留痕)
# --------------------------------------------------------------------------- #

def test_registry_audits_block_mark_error(tmp_path):
    r = HookRegistry()
    r.bind_workspace(tmp_path)
    r.register(_rule("pre_tool_call", name="r1", when={"tool": "t"}))
    r.run("pre_tool_call", {"tool": "t", "arguments": {}})
    audit = json.loads((tmp_path / ".coworker" / "hooks-audit.json").read_text())
    kinds = {e["event"] for e in audit}
    assert {"register", "block"} <= kinds
    assert any(e["event"] == "block" and e["rule"] == "r1" for e in audit)


def test_load_workspace_records_load_and_rejects(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / ".coworker").mkdir()
    (ws / ".coworker" / "hooks.json").write_text(json.dumps([
        {"hook_point": "goal_transition", "name": "from-file",
         "when": {"state_to": "DONE"}, "action": "block", "reason": "从文件"},
        {"hook_point": "nope", "name": "bad", "when": {"tool": "t"},
         "action": "block", "reason": "x"},
    ]))
    r = HookRegistry()
    res = r.load_workspace(ws)
    assert res["ok"] and res["loaded"] == ["from-file"]
    assert res["rejected"] and res["rejected"][0]["name"] == "bad"
    # the load action itself lands in the audit — which rules entered
    audit = json.loads((ws / ".coworker" / "hooks-audit.json").read_text())
    load = [e for e in audit if e["event"] == "load"]
    assert load and load[0]["loaded"] == ["from-file"] and load[0]["rejected"]


def test_remove_rule(tmp_path):
    r = HookRegistry()
    r.bind_workspace(tmp_path)
    r.register(_rule("pre_tool_call", name="r1", when={"tool": "t"}))
    assert r.remove("r1")["ok"]
    assert r.run("pre_tool_call", {"tool": "t", "arguments": {}}).action == "allow"
    assert not r.remove("r1")["ok"]
