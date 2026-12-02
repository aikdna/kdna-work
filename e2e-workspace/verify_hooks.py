"""W10.6 E2E — lifecycle hooks: a REAL pre-tool hook intercepts a write.

Acceptance (TASK-QUEUE W10.6): one real hook e2e — a pre-tool hook blocks a
write operation. Plus the goal_transition gate and the load-visibility rule
(硬要求 2: 加载留痕).

Deterministic: scripted child (no LLM), the hook is the machine rule. The
engine/subagent flow is real — the child's write_file actually runs through
authorize → pre_tool_call hook → (blocked) → tool-error result.
"""

import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_TMP = Path(tempfile.mkdtemp(prefix="kdna-hooks-e2e-"))

sys.path.insert(0, str(ROOT / "kdna-work"))

from coworker.hooks import registry as hooks  # noqa: E402
from coworker.providers import (  # noqa: E402
    AssistantTurn,
    ModelCapabilities,
    ProviderClient,
    ToolCall,
)
from coworker.subagents.core import SubagentStore  # noqa: E402
from coworker.subagents.runner import SubagentRunner  # noqa: E402
from coworker.goals.core import GoalStore  # noqa: E402

WS = _TMP / "ws"
WS.mkdir(parents=True, exist_ok=True)


class ScriptedProvider(ProviderClient):
    def __init__(self, turns):
        self._turns = list(turns)

    def complete(self, *, model, messages, tools=None, **settings):
        return self._turns.pop(0)

    def capabilities(self, model):
        return ModelCapabilities()


def _text(text):
    return AssistantTurn(text=text, finish_reason="stop")


def _tool(name, args, cid="c1"):
    return AssistantTurn(
        tool_calls=[ToolCall(id=cid, name=name, arguments=args)],
        finish_reason="tool_calls",
    )


def main() -> int:
    # the machine rule: writes outside src/ are blocked at pre_tool_call
    hooks.bind_workspace(WS)
    hooks.register({
        "hook_point": "pre_tool_call",
        "name": "no-write-outside-src",
        "when": {"tool": "write_file", "path_prefix_not": "src/"},
        "action": "block",
        "reason": "私规：只允许写 src/",
    })

    # ------------------------------------------------------------------ #
    # 1. real pre-tool interception: the child's write to evil.py is blocked
    # ------------------------------------------------------------------ #
    provider = ScriptedProvider([
        _tool("write_file", {"path": "evil.py", "content": "bad"}, "w1"),
        _text("wrote evil.py\n## Judgment Compliance\n"),
    ])
    runner = SubagentRunner(
        workspace=WS, provider=provider, model="gpt-5.6-sol",
        store=SubagentStore(WS),
    )
    record = runner.spawn({
        "description": "写一个文件",
        "tools": {"grant": ["write_file"], "mode": "auto"},
    })
    # the write was blocked: evil.py does NOT exist
    assert not (WS / "evil.py").exists(), "hook should have blocked the write"
    # the child still completed (its report is unaffected)
    assert record["state"] == "COMPLETED", record["state"]
    # the block is in the hooks audit
    audit = []
    audit_file = WS / ".coworker" / "hooks-audit.json"
    if audit_file.is_file():
        import json
        audit = json.loads(audit_file.read_text(encoding="utf-8"))
    blocks = [e for e in audit if e["event"] == "block"]
    assert any(b["rule"] == "no-write-outside-src" and b["tool"] == "write_file"
               for b in blocks), audit
    print("✓ W10.6: real pre-tool hook blocked a write outside src/ (audited)")

    # ------------------------------------------------------------------ #
    # 2. allowed path: a write inside src/ passes the hook
    # ------------------------------------------------------------------ #
    runner2 = SubagentRunner(
        workspace=WS,
        provider=ScriptedProvider([
            _tool("write_file", {"path": "src/good.py", "content": "ok"}, "g1"),
            _text("wrote src/good.py"),
        ]),
        model="gpt-5.6-sol", store=SubagentStore(WS),
    )
    rec2 = runner2.spawn({
        "description": "写 src 内文件",
        "tools": {"grant": ["write_file"], "mode": "auto"},
    })
    assert (WS / "src" / "good.py").read_text() == "ok"
    assert rec2["state"] == "COMPLETED"
    print("✓ W10.6: write inside src/ passes the hook")

    # ------------------------------------------------------------------ #
    # 3. goal_transition gate: a machine rule refuses REVIEW→PLAN
    # ------------------------------------------------------------------ #
    s = GoalStore(WS)
    g = s.create("hook-goal", {"desired_end_state": "x",
                               "verification_evidence": "y"})["goal"]["goal_id"]
    hooks.register({
        "hook_point": "goal_transition",
        "name": "no-loop-after-verify",
        "when": {"state_from": "REVIEW", "state_to": "PLAN"},
        "action": "block",
        "reason": "机器规则：REVIEW 不回头",
    })
    s.activate(g)
    s.advance(g, "EXECUTE", tool_calls=1)
    s.advance(g, "VERIFY", evidence={"kind": "manual", "note": "x"})
    assert s.advance(g, "REVIEW")["ok"]
    r = s.advance(g, "PLAN")
    assert not r["ok"] and "hook_blocked" in r["error"], r
    assert s.get(g)["state"] == "REVIEW"  # state unchanged
    print("✓ W10.6: goal_transition gate refused REVIEW→PLAN (state unchanged)")

    # ------------------------------------------------------------------ #
    # 4. 硬要求 2 — load visibility: hooks.json load lands in the audit
    # ------------------------------------------------------------------ #
    from coworker.hooks import HookRegistry  # noqa: E402

    ws2 = _TMP / "ws-load"
    ws2.mkdir()
    (ws2 / ".coworker").mkdir()
    (ws2 / ".coworker" / "hooks.json").write_text(
        '[\n  {"hook_point": "subagent_spawn", "name": "no-spawn-ghost",'
        ' "when": {"field_matches": {"package.description": "^ghost"}},'
        ' "action": "block", "reason": "不许 spawn ghost"}\n]\n',
        encoding="utf-8",
    )
    r3 = HookRegistry()
    loaded = r3.load_workspace(ws2)
    assert loaded["ok"] and loaded["loaded"] == ["no-spawn-ghost"], loaded
    load_audit = (ws2 / ".coworker" / "hooks-audit.json")
    assert load_audit.is_file()
    import json
    la = json.loads(load_audit.read_text(encoding="utf-8"))
    assert any(e["event"] == "load" and e["loaded"] == ["no-spawn-ghost"]
               for e in la)
    # the loaded rule actually enforces (subagent_spawn gate)
    r3.bind_workspace(ws2)
    refused = r3.run("subagent_spawn", {"subagent_id": "sub-x",
                                        "package": {"description": "ghost task"},
                                        "goal_id": None})
    assert refused.action == "block"
    print("✓ W10.6: hooks.json load is audited + the loaded rule enforces")

    print("\nALL HOOKS E2E CHECKS PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
