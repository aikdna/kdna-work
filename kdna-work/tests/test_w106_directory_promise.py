"""**W32 假称收口**（第 106 回合，2026-09-28）——**目录/提示里的承诺必须为真**。

第 106 件查出（顾问只读复现）：`codemode` 档下目录宣称 `Full signatures given to 13` 并给 13 个名字打 `*`
（含义逐字＝"this turn has the full signature"），但**真正发出去的工具表只有 6 件** ⇒ **8 件是假称**。
本件把 `wanted |= set(chosen)` 接上（承诺为真），并把它做成**机器断言**（＋负向）。
"""

from __future__ import annotations

import asyncio
import re
from pathlib import Path

import pytest

from coworker.agent import build_engine, tool_directory_parts
from coworker.agents.cowork import cowork_agent
from coworker.providers import AssistantTurn, ModelCapabilities, ProviderClient, ToolCall
from coworker.server.manager import SessionManager


def _engine(tmp_path: Path, name: str = "gate"):
    ws = tmp_path / name / "ws"
    ws.mkdir(parents=True)
    manager = SessionManager(workspace=ws, data_dir=tmp_path / name / "state")
    engine = manager.get_engine(name, agent="cowork", workspace=str(ws))
    engine.tool_loading = "codemode"
    # Settle legitimate post-build registrations before measuring/cutting wiring.
    engine.outbound_tools()
    text, chosen = tool_directory_parts(engine.registry)
    engine._directory_chosen = tuple(chosen)
    return engine, text, chosen


def _starred(text: str) -> set[str]:
    return {m for m in re.findall(r"([A-Za-z_][A-Za-z0-9_]*)\*", text)}


def _table(engine) -> set[str]:
    return {str((s.get("function") or {}).get("name") or "") for s in (engine.outbound_tools() or [])}


# ── (ii) 守门断言：目录里打 `*` 的名字**必须**在 outbound_tools() 里 ──────────


def test_every_starred_name_is_actually_sent(tmp_path):
    engine, text, chosen = _engine(tmp_path)

    starred = _starred(text)
    sent = _table(engine)

    assert starred, "目录里应当有打了 * 的名字"
    assert starred <= sent, f"假称：{sorted(starred - sent)}"
    assert set(chosen) | {"list_files", "read_file", "run_shell", "todo_write", "write_file"} <= sent
    assert "search_tools" in sent                       # 常驻那一件也照发


def test_first_default_codemode_request_can_ask_grouped_questions(tmp_path):
    questions = [
        {"question": "Which topic?", "header": "Topic", "options": ["History", "Design"]},
        {"question": "How much time?", "header": "Time", "options": ["One hour", "Two hours"]},
    ]
    asked = []
    outbound = []

    class FirstQuestionProvider(ProviderClient):
        def complete(self, *, tools, **kwargs):
            outbound.append({tool["function"]["name"]: tool for tool in tools or []})
            if len(outbound) == 1:
                assert "questions" in outbound[0]["ask_user"]["function"]["parameters"]["properties"]
                assert "current_time" in outbound[0]
                return AssistantTurn(
                    tool_calls=[ToolCall("first-question", "ask_user", {"questions": questions})],
                    finish_reason="tool_calls",
                )
            return AssistantTurn(text="The visit plan is ready.")

        def capabilities(self, model):
            return ModelCapabilities()

    async def answer(args, call_id):
        asked.append((call_id, args))
        return {"answers": {"Topic": "Design", "Time": "One hour"}}

    engine = build_engine(
        agent=cowork_agent(), workspace=tmp_path, provider=FirstQuestionProvider(), question_asker=answer,
    )
    try:
        async def run():
            return [event async for event in engine.run("Plan a short visit for me.")]

        asyncio.run(run())
        assert engine.tool_loading == "codemode"
        assert asked == [("first-question", {"questions": questions})]
        assert engine._turn_tool_loads == set()
        assert outbound[0]["ask_user"] == engine.registry.get("ask_user").schema
        assert outbound[0]["current_time"] == engine.registry.get("current_time").schema
    finally:
        engine.executor.close()


def test_codemode_directory_only_promises_registered_resident_tools(tmp_path):
    from test_durable_resume import ScriptedProvider

    engine = build_engine(agent=cowork_agent(), workspace=tmp_path, provider=ScriptedProvider([]))
    try:
        text, _ = tool_directory_parts(engine.registry)
        assert "ask_user" not in _starred(text) and "ask_user" not in _table(engine)
        assert "current_time" in _starred(text) and "current_time" in _table(engine)
        assert f"Full signatures given to {len(_starred(text))};" in text
    finally:
        engine.executor.close()


def test_negative_cutting_the_wiring_makes_the_promise_false(tmp_path):
    """**负向**：把接线掐掉（`_directory_chosen = ()`）⇒ 上面那条断言**当场红**。"""

    engine, text, _chosen = _engine(tmp_path, "cut")
    engine._directory_chosen = ()                       # **掐掉接线**（第 106 件之前的状态）

    starred, sent = _starred(text), _table(engine)

    missing = sorted(starred - sent)
    assert missing, "掐掉接线后应当出现假称"
    with pytest.raises(AssertionError):
        assert starred <= sent
    assert len(missing) == 6                            # kdna_catalog 替换旧工具后目录预算内选出 6 件


# ── (iv) 扩闸：可复用的 R4 检查 ＋ 一条负向 ─────────────────────────────────


def test_gate_check_reports_nothing_on_the_tree_and_red_when_cut():
    import importlib.util

    root = Path(__file__).resolve().parents[2]
    spec = importlib.util.spec_from_file_location(
        "check_declared_consumers", str(root / "scripts" / "check_declared_consumers.py"))
    gate = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gate)

    assert gate.directory_promise_problems() == []
    red = gate.directory_promise_problems(cut_the_wiring=True)
    assert red and red[0].startswith("FALSE_PROMISE:")


# ── (iii) W32 静态渲染重算：接线后每轮固定量（提示 ＋ 表）────────────────────


def test_recomputed_static_overhead_after_the_wiring(tmp_path):
    """接线之后，`codemode` 的每轮固定量＝**提示（含目录）＋ 表**；把它钉在测试里免得数字漂。"""

    import json

    from coworker.compaction import estimate_tokens

    engine, text, _chosen = _engine(tmp_path, "render")
    prompt_with_dir = f"{(engine._current_instructions or '')}\n\n{text}".strip()
    table = engine.outbound_tools() or []

    prompt_tokens = estimate_tokens([{"role": "assistant", "content": prompt_with_dir}])
    table_tokens = estimate_tokens([{"role": "assistant",
                                     "content": json.dumps(table, ensure_ascii=False, sort_keys=True)}])

    assert len(table) == 15                             # 常驻 7 ＋ chosen 6 ＋ search 1 ＋ spill reader 1
    assert table_tokens > 900                           # **不再是旧数 902**（假称时才有那个数）
    assert prompt_tokens + table_tokens < 16_318        # 仍比 eager 省
