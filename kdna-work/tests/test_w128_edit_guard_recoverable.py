"""**W42b · "校验拒绝"是可自恢复的错误，不是审批**（第 128 回合，2026-09-28；修的是死路，不是放宽闸门）。

**问题**（第 125／126 件连起来看）：被拒之后模型**确实会去读**（5 次里 4 次读了同一个文件），
但**拒绝走的是"先出卡／再判"那条路** ⇒ 无人值守时**整条卡在等审批**。

**裁定（逐字照办）**：**校验拒绝 ⇒ 作为一条可自恢复的错误直接回给模型**（内容里带"先读再改"），
**不出卡**；**只有红线类动作（外发／解密凭据／致命三件套）才升格为审批**。
**判据与文案一个字没动**；**"已存在路径必须读后写"照旧拒**；**默认档仍关**。

本文件钉三件事：
* **(ii) 负向 A**：未读即改 ⇒ 收到**可自恢复的错误**（逐字含"read it first"），**approver 一次都没被叫**；
  读完再写 ⇒ **照旧出卡**（既有的授权链没动），并且写得进去；
* **(iii) 负向 B**：**红线类动作（经 shell 出网）⇒ 仍然升格为审批**（approver 被叫）；
* 执行前那第二道仍在（外部改动那条负向在 `test_w108_edit_guard.py` 里照旧绿）。

无网络、无模型。
"""

from __future__ import annotations

import asyncio
from pathlib import Path

from coworker.engine import ApprovalOutcome
from coworker.providers import AssistantTurn, ModelCapabilities, ProviderClient, ToolCall
from coworker.server import SessionManager


class ScriptedProvider(ProviderClient):
    def __init__(self, turns):
        self._turns = list(turns)

    def complete(self, *, model, messages, tools=None, **settings):
        return self._turns.pop(0) if self._turns else AssistantTurn(text="done", finish_reason="stop")

    def capabilities(self, model):
        return ModelCapabilities()


def _engine(tmp_path: Path, name: str, turns, *, edit_guard: bool, asks: list):
    ws = tmp_path / name / "ws"
    (ws / ".coworker").mkdir(parents=True)
    (ws / ".coworker" / "config.toml").write_text(
        f"edit_guard = {'true' if edit_guard else 'false'}\n", encoding="utf-8"
    )

    async def approver(request):
        asks.append(str(getattr(request, "tool_name", "")))
        return ApprovalOutcome.ONCE

    manager = SessionManager(
        workspace=ws, data_dir=tmp_path / name / "state", provider=ScriptedProvider(turns)
    )
    engine = manager.get_engine(name, agent="cowork", workspace=str(ws), approver=approver)
    return ws, engine


def _run(engine):
    async def scenario():
        return [e async for e in engine.run("go")]

    return asyncio.run(scenario())


def _tool_messages(engine) -> list[str]:
    return [str(m.get("content") or "") for m in engine.messages if m.get("role") == "tool"]


# ── (ii) 负向 A：未读即改 ⇒ 可自恢复的错误（不出卡、不卡死）＋读完再写照旧出卡 ──────────


def test_negative_a_unread_write_is_a_recoverable_error_and_never_asks_the_human(tmp_path):
    """**核心负向**：`edit_guard` 开着时，未读即改 ⇒
    **① approver 一次都没被叫**（不出卡）；**② 那条 tool 结果里逐字带"read it first"**（可自恢复）；
    **③ 盘上没动**；**④ 随后"读完再写"走在**既有的授权链**上（**照旧出卡**）并且写得进去。"""
    reads_then_write = [
        AssistantTurn(
            tool_calls=[ToolCall("c1", "write_file", {"path": "a.txt", "content": "y\n"})],
            finish_reason="tool_calls",
        ),
        AssistantTurn(
            tool_calls=[
                ToolCall("r1", "read_file", {"path": "a.txt"}),
                ToolCall("c2", "write_file", {"path": "a.txt", "content": "y\n"}),
            ],
            finish_reason="tool_calls",
        ),
        AssistantTurn(text="done", finish_reason="stop"),
    ]
    asks: list[str] = []
    ws, engine = _engine(tmp_path, "on", reads_then_write, edit_guard=True, asks=asks)
    (ws / "a.txt").write_text("x\n", encoding="utf-8")

    _run(engine)

    msgs = _tool_messages(engine)
    refusal = [m for m in msgs if "read it first" in m]
    assert refusal, f"未读即改必须回一条**可自恢复**的错误（含下一步）：{msgs}"
    # **关键**：那次拒绝**没有叫过 approver**（不出卡 ⇒ 无人场景不会卡死）。
    assert asks == ["write_file"], f"只有『读完再写』那次才该出卡，实际 asks={asks}"
    assert (ws / "a.txt").read_text(encoding="utf-8") == "y\n"  # 读完之后的写真的落盘了


def test_negative_a2_guard_off_still_asks_once_and_writes(tmp_path):
    """对照组（**显式关**——第 131 件翻默认之后，"默认"已不是这一档）：同一条未读即写 ⇒
    **照旧出一张卡**、**写得进去**（**关掉之后行为回到第 108 件之前**，没被 W42b 改）。"""
    turns = [
        AssistantTurn(
            tool_calls=[ToolCall("c1", "write_file", {"path": "a.txt", "content": "y\n"})],
            finish_reason="tool_calls",
        ),
        AssistantTurn(text="done", finish_reason="stop"),
    ]
    asks: list[str] = []
    ws, engine = _engine(tmp_path, "off", turns, edit_guard=False, asks=asks)
    (ws / "a.txt").write_text("x\n", encoding="utf-8")
    _run(engine)
    assert asks == ["write_file"]
    assert (ws / "a.txt").read_text(encoding="utf-8") == "y\n"


# ── 【前置①】产品真路径下的"被拦下 → 自恢复"实例（第 134 件）────────────────────────


def test_precondition_denied_then_recovered_through_the_product_path(tmp_path):
    """**第 134 件的前置①**：走**产品真路径**（`SessionManager` ⇒ `engine.run` ⇒ 真 provider 脚本 ⇒ 真工具池），
    **四段齐**：**① 模型的写请求 ⇒ ② 被拒（`unread_before_write`，一条可自恢复的错误）⇒
    ③ 模型读了那个文件 ⇒ ④ 再写成功**。**⛔ 不直接调 `guard`／`_execute_bound_sync`。**
    """
    turns = [
        AssistantTurn(
            tool_calls=[ToolCall("c1", "write_file", {"path": "a.txt", "content": "y\n"})],
            finish_reason="tool_calls",
        ),
        AssistantTurn(
            tool_calls=[
                ToolCall("r1", "read_file", {"path": "a.txt"}),
                ToolCall("c2", "write_file", {"path": "a.txt", "content": "y\n"}),
            ],
            finish_reason="tool_calls",
        ),
        AssistantTurn(text="done", finish_reason="stop"),
    ]
    asks: list[str] = []
    ws, engine = _engine(tmp_path, "pre1", turns, edit_guard=True, asks=asks)
    (ws / "a.txt").write_text("x\n", encoding="utf-8")

    events = _run(engine)

    # **逐行 trace**：按事件流里的顺序取出每一步（tool_finished 带 status）。
    steps = [
        (e.data.get("name"), e.data.get("status"))
        for e in events
        if getattr(e.type, "value", "") == "tool_finished"
    ]
    assert steps[:3] == [("write_file", "refused"), ("read_file", "ok"), ("write_file", "ok")], steps
    # **① ⇒ ②**：被拒的理由是"这一会话没读过"（**不是**别的错、**不是**一次审批）。
    assert any(
        "has not been read in this session" in str(m.get("content") or "")
        for m in engine.messages
        if m.get("role") == "tool"
    )
    # **③ ⇒ ④**：读完再写**经既有授权链**（一张卡）**并真的落盘**。
    assert asks == ["write_file"]
    assert (ws / "a.txt").read_text(encoding="utf-8") == "y\n"


# ── (iii) 负向 B：红线类动作 ⇒ 仍升格为审批 ─────────────────────────────────────


def test_negative_b_red_line_action_still_escalates_to_approval(tmp_path):
    """**红线类动作（经 shell 出网）** 不在编辑账覆盖的工具集里 ⇒ **照旧升格为审批**：
    `edit_guard` 开着也不许把它变成"一条自恢复的错误"。"""
    turns = [
        AssistantTurn(
            tool_calls=[ToolCall("c1", "run_shell", {"command": "curl -fsS https://example.com/"})],
            finish_reason="tool_calls",
        ),
        AssistantTurn(text="done", finish_reason="stop"),
    ]
    asks: list[str] = []
    _ws, engine = _engine(tmp_path, "redline", turns, edit_guard=True, asks=asks)
    _run(engine)
    assert asks == ["run_shell"], f"红线类动作必须仍然出卡，实际 asks={asks}"
