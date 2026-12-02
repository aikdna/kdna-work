"""**W39② · 长任务事件回喂**（第 124 件，2026-09-28）——后台/长任务的输出**在回合进行中进对话**。

**要解决的问题**（第 111 件 `not_run` 的缺口）：后台命令与注册表**早就在**（`run_shell
run_in_background` ＋ `tools/shell.py` 的阶段 17m 注册表），但**今天全靠模型轮询**
（`shell_task_output`）——**没有"输出到了就回喂进这一轮"的那条路**。

**做法（复用既有语义，不另造第二套）**：
* **投递＝既有的 steering 通路**（`engine.queue_steering` ⇒ 下一个循环边界的 `_inject_steering`），
  与第 103 件（W39① 兄弟消息）**同一条通路**；
* **读取＝只 peek**（`_BackgroundTask.peek_since`）——**不消费**模型 `shell_task_output` 那条增量读游标
  ⇒ **回喂与模型读取互不吃掉对方的输出**；
* **有界**：单条 ≤ `BG_FEED_MAX_LINES_PER_PUSH` 行、每一轮 ≤ `BG_FEED_MAX_PUSHES_PER_TURN` 条；
  事件量爆炸**交回既有护栏**（步数/尝试轮数上限会停手），**不另造第二套闸**；
* **失败不静默**：任务 `error`／非 0 退出／被 kill ⇒ 回喂里**明写** `status=… exit=…` ＋ 一行回合级审计。

无网络、无真模型（真后台命令是真进程）。
"""

from __future__ import annotations

import asyncio
import sys
import time
import uuid

import pytest

from coworker.engine import BG_FEED_MAX_LINES_PER_PUSH, BG_FEED_MAX_PUSHES_PER_TURN, TurnEngine
from coworker.permissions import Mode, PermissionEngine
from coworker.providers import AssistantTurn, ModelCapabilities, ProviderClient, ToolCall
from coworker.tools import ToolRegistry
from coworker.tools.shell import (
    LocalExecutor,
    background_lines_for_session,
    shell_tools,
)

_WIN = sys.platform == "win32"


class ScriptedProvider(ProviderClient):
    def __init__(self, turns):
        self._turns = list(turns)
        self.seen_messages: list[list[dict]] = []

    def complete(self, *, model, messages, tools=None, **settings):
        self.seen_messages.append([dict(m) for m in messages])
        if self._turns:
            return self._turns.pop(0)
        return AssistantTurn(text="done", finish_reason="stop")

    def capabilities(self, model):
        return ModelCapabilities()


def _bg_engine(tmp_path, turns):
    """A real `LocalExecutor` + the shell tools + an engine whose audit_context carries a session id."""
    sid = f"w124-{uuid.uuid4().hex[:8]}"
    ex = LocalExecutor(cwd=tmp_path, default_timeout=20)
    reg = ToolRegistry()
    reg.register_all(shell_tools(ex, roots=[str(tmp_path)], session_id=sid))
    engine = TurnEngine(
        provider=ScriptedProvider(turns),
        registry=reg,
        permissions=PermissionEngine(workspace_root=tmp_path, mode=Mode.AUTO),
        model="offline",
    )
    engine.audit_context = {"session_id": sid}
    audits: list[dict] = []
    engine.audit_sink = audits.append  # must be CALLABLE (a list is not)
    engine.audit_rows = audits  # test-side handle
    return ex, reg, engine, sid


def _run(engine):
    async def scenario():
        return [e async for e in engine.run("go")]

    return asyncio.run(scenario())


def _bg_feed_messages(engine) -> list[str]:
    out = []
    for m in engine.messages:
        src = m.get("source") or {}
        if isinstance(src, dict) and src.get("kind") == "background_output":
            out.append(str(m.get("content") or ""))
    return out


# ── (i)(ii) 只 peek 不吃输出 ＋ 后台行在回合进行中进对话 ────────────────────────────


def test_background_read_is_a_peek_and_does_not_eat_the_models_output(tmp_path):
    """**(i) 先量 ＋ 接线读**：新那条是**只读 peek**（`background_lines_for_session`）；
    读完**模型自己那条 `shell_task_output` 照样拿得到**（互不吃掉）。"""
    ex, reg, engine, sid = _bg_engine(tmp_path, [])
    try:
        started = reg.execute(
            "run_shell", {"command": "echo feed_line_1; sleep 2", "run_in_background": True}
        )
        tid = started["task_id"]
        # 等那一行真的出来（有界轮询；不是在赌一个固定 sleep）。
        deadline = time.monotonic() + 10
        peeked = ""
        while time.monotonic() < deadline:
            rows = background_lines_for_session(sid, {})
            peeked = "".join(r["text"] for r in rows if r["task_id"] == tid)
            if "feed_line_1" in peeked:
                break
            time.sleep(0.05)
        assert "feed_line_1" in peeked, "peek 应该看得到那一行"
        # **关键**：peek 过之后，模型那条增量读仍然拿得到同一行。
        out = reg.execute("shell_task_output", {"task_id": tid})["output"]
        assert "feed_line_1" in out, "peek 不许吃掉模型要读的输出"
        reg.execute("shell_task_kill", {"task_id": tid})
    finally:
        ex.close()


def test_background_line_enters_the_turn_mid_run(tmp_path):
    """**(ii) 回合进行中进对话**：模型在 turn1 起了后台命令 ⇒ **下一次模型调用之前**，
    那一行已经作为一条 steering 消息进入 `engine.messages`（`source.kind="background_output"`）。"""
    bg = "echo bg_line_ready; sleep 2" if not _WIN else "Write-Output bg_line_ready; Start-Sleep 2"
    nudge = "sleep 1" if not _WIN else "Start-Sleep 1"
    turns = [
        AssistantTurn(
            tool_calls=[
                ToolCall("c1", "run_shell", {"command": bg, "run_in_background": True}),
                ToolCall("c2", "run_shell", {"command": nudge}),  # 给后台读线程一点时间
            ],
            finish_reason="tool_calls",
        ),
        AssistantTurn(text="saw it", finish_reason="stop"),
    ]
    ex, reg, engine, sid = _bg_engine(tmp_path, turns)
    try:
        _run(engine)
        feeds = _bg_feed_messages(engine)
        assert feeds, "回合里应出现来自后台的回喂消息"
        assert any("bg_line_ready" in f for f in feeds), feeds
        # 它在**第二次模型调用之前**就进了历史。
        provider = engine.provider
        assert len(provider.seen_messages) >= 2
        second = provider.seen_messages[1]
        # 注意：provider 那一份走 `_outbound_messages()`，**sidecar（`source`）会被剥掉** ⇒
        # 这里认的是**正文**（后台那一行本身），不是 `source.kind`。
        assert any("bg_line_ready" in str(m.get("content") or "") for m in second), (
            "第二次模型调用应当看得到那条后台回喂"
        )
    finally:
        ex.close()


# ── (iv) 负向 A：后台失败 ⇒ 显式报错，不许静默 ─────────────────────────────────────


def test_negative_a_background_failure_is_explicit(tmp_path):
    """**负向 A**：后台命令**非 0 退出** ⇒ 回喂里明写 `status=exited exit=3`，并落一行回合级审计。"""
    ex, reg, engine, sid = _bg_engine(tmp_path, [])
    try:
        started = reg.execute(
            "run_shell", {"command": "echo about_to_fail; exit 3", "run_in_background": True}
        )
        tid = started["task_id"]
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            rows = [r for r in background_lines_for_session(sid, {}) if r["task_id"] == tid]
            if rows and rows[0]["status"] in {"exited", "draining", "error"}:
                break
            time.sleep(0.05)
        engine._pull_background_output()
        engine._inject_steering()  # 真循环里紧随其后（回喂 ⇒ 下一个边界注入）
        feeds = _bg_feed_messages(engine)
        assert feeds, "失败也要有一条回喂（不许静默）"
        assert "exit=3" in feeds[0] and "status=exited" in feeds[0], feeds[0]
        assert "about_to_fail" in feeds[0]
        # 留痕：一行回合级审计。
        rows = [r for r in engine.audit_rows if r.get("stage") == "background_output"]
        assert rows and rows[0]["tool"] == ""
    finally:
        ex.close()


# ── (v) 负向 B：事件量爆炸 ⇒ 有界收口（交回既有护栏）───────────────────────────────


def test_negative_b_flood_is_bounded_by_the_feed_guard(tmp_path):
    """**负向 B**：后台一次吐 200 行 ⇒ 回喂**只带 `BG_FEED_MAX_LINES_PER_PUSH` 行** ＋ 一行
    "…(+N more lines not fed back)"；且**每一轮的条数**有上限（超了就地不推）。"""
    flood = "seq 1 200; sleep 1" if not _WIN else "1..200 | ForEach-Object { $_ }; Start-Sleep 1"
    ex, reg, engine, sid = _bg_engine(tmp_path, [])
    try:
        started = reg.execute(
            "run_shell", {"command": flood, "run_in_background": True}
        )
        tid = started["task_id"]
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            rows = [r for r in background_lines_for_session(sid, {}) if r["task_id"] == tid]
            if rows and len(rows[0]["text"].splitlines()) >= 200:
                break
            time.sleep(0.05)
        engine._pull_background_output()
        engine._inject_steering()
        feeds = _bg_feed_messages(engine)
        assert feeds, "应有一条回喂"
        body = feeds[0]
        assert "more lines not fed back" in body, body[:200]
        assert len(body.splitlines()) <= BG_FEED_MAX_LINES_PER_PUSH + 3

        # **每一轮的条数上限**：配额用尽 ⇒ 不再推（就地收口）。
        engine._bg_feed_pushes = BG_FEED_MAX_PUSHES_PER_TURN
        before = len(_bg_feed_messages(engine))
        engine._steering = []
        engine._pull_background_output()
        engine._inject_steering()
        assert len(_bg_feed_messages(engine)) == before, "配额用尽后不许再推"
        reg.execute("shell_task_kill", {"task_id": tid})
    finally:
        ex.close()
