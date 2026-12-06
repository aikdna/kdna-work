"""930 03 线 · 长任务连续性：中途改要求 × 长输出 × 两次压缩 × 停止保存重建。

路线图（`docs/general-agent-roadmap.md` §6 阶段二第 03 行）要求的验收形态是：

> 中途改要求、长输出、两次压缩、停止保存重建后保留目标/约束/证据/未决操作；
> 未知副作用不重跑，完成前自检。模型摘要失真与产品丢上下文必须分开。

本文件把这句话拆成**两类互不替代**的事实，分开取证：

* **模型侧（摘要失真）**：压缩摘要由模型产出，可能遗漏约束/文件/更正。下面的
  `LossySummarizer` 就是一条**故意有损**的摘要 stub——**任何仍然存活的约束或证据，
  都不许归功于模型记住了**，只能来自 CODE 的机械通道。
* **产品侧（丢上下文）**：机械通道（`user_messages` / working state / recent files）
  不经过模型。它在**重复压缩**之后是否仍出现在出站视图里，是产品连续性问题，
  与摘要质量无关。

反例的形态（修前红）：第一次压缩时早期写入的文件是**机械证据**；到第二次压缩，
`build_state` / `trim_state` 只用**新 span** 重新抽取 working state 与 recent files，
早期证据整段消失——即使它当年是 CODE 抽的、零幻觉风险。此刻连续性**完全押在模型
摘要上**：一条有损摘要 = 证据无痕丢失。这与"模型摘要失真"是两回事，故分开记录。
"""

from __future__ import annotations

import asyncio
import json
from copy import deepcopy
from pathlib import Path

import pytest

from coworker.compaction import (
    CompactionState,
    apply_to_outbound,
    build_state,
    compacted_block,
    extract_working_state,
    merge_recent_files,
    merge_working_state,
    parse_working_state,
    render_working_state,
    trim_state,
)
from coworker.providers import (
    AssistantTurn,
    ModelCapabilities,
    ProviderClient,
    ToolCall,
)
from coworker.providers.base import TokenUsage

#: 两条**持续约束**＋输入来源：写进最早那条用户请求里，后面不再重复。
INITIAL_REQUEST = (
    "把 source.csv 汇总成 report.md。"
    "约束A：不要对外发送任何邮件。约束B：金额一律保留两位小数。"
)
#: 中途改要求：只更正一个事实（货币从人民币改成美元）。
CORRECTION = "更正：报告改用美元 USD，不是人民币。"

#: 故意有损的摘要：不含约束、不含文件名、不含更正。任何存活都得靠机械通道。
LOSSY_SUMMARY = "## Primary request and intent\n继续手头的报告工作。"


class LossySummarizer(ProviderClient):
    """摘要调用回一条有损摘要；主对话调用由子类/队列负责。"""

    def __init__(self, text: str = LOSSY_SUMMARY) -> None:
        self.text = text
        self.summary_calls = 0

    def complete(self, *, model, messages, tools=None, **settings):
        self.summary_calls += 1
        return AssistantTurn(text=self.text, finish_reason="stop")

    def capabilities(self, model):
        return ModelCapabilities()


def _call(call_id: str, name: str, args: dict) -> dict:
    return {
        "role": "assistant",
        "content": None,
        "tool_calls": [
            {
                "id": call_id,
                "type": "function",
                "function": {"name": name, "arguments": json.dumps(args)},
            }
        ],
    }


def _result(call_id: str, payload: dict) -> dict:
    return {"role": "tool", "tool_call_id": call_id, "content": json.dumps(payload),
            "_display": {"tool_status": "ok"}}


def _filler(turns: range, *, bulk: int = 6000) -> list[dict]:
    out: list[dict] = []
    for i in turns:
        out.append({"role": "user", "content": f"继续第 {i} 步"})
        out.append({"role": "assistant", "content": "y" * bulk})
    return out


def _history(written_path, *, bulk: int = 6000, turns: range = range(10)) -> list[dict]:
    """system ＋ 早期请求（含两条约束）＋ 一次真实写入的证据 ＋ 大量后续输出。"""
    messages: list[dict] = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": INITIAL_REQUEST},
        _call("w1", "write_note", {"path": str(written_path)}),
        _result("w1", {"ok": True, "chars": 42}),
        {"role": "assistant", "content": "已写入目标文件 " + "x" * bulk},
    ]
    messages += _filler(turns, bulk=bulk)
    return messages


def _grow(messages: list[dict], *, start: int, stop: int, bulk: int = 6000) -> None:
    messages += _filler(range(start, stop), bulk=bulk)


# --------------------------------------------------------------------------- #
# 反例（修前红）：第二次压缩把**机械**证据整段丢掉
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("mode", ["summary", "trim"])
def test_second_compaction_keeps_mechanical_evidence(tmp_path, mode):
    """早期写入的文件在两段压缩之后仍是机械证据，而不是只剩模型摘要。"""
    target = tmp_path / "report.md"
    target.write_text("amount,currency\n1.00,USD\n", encoding="utf-8")
    messages = _history(target)
    provider = LossySummarizer()

    first = (
        build_state(messages, provider=provider, model="offline", keep_tokens=1500)
        if mode == "summary"
        else trim_state(messages, fraction=0.5)
    )
    assert first is not None
    # ① 第一次压缩：CODE 抽出的机械证据确实在（这一段今天就是绿的）。
    assert str(target) in first.working_state
    assert any(f["path"] == str(target) for f in first.recent_files)
    # 用户原话（目标与两条约束）也在机械通道里，不依赖摘要。
    assert INITIAL_REQUEST in first.user_messages

    _grow(messages, start=10, stop=18)
    gather = build_state if mode == "summary" else trim_state
    second = (
        build_state(messages, provider=provider, model="offline", keep_tokens=1500, prior=first)
        if mode == "summary"
        else trim_state(messages, prior=first, fraction=0.5)
    )
    assert second is not None and second.boundary_index > first.boundary_index

    block = compacted_block(second)
    # ② 第二次压缩之后：早期证据**仍然是机械的**（修前这里整段消失，只剩有损摘要）。
    assert str(target) in second.working_state, "机械工作状态在第二次压缩后丢失"
    assert str(target) in block, "出站压缩块里没有早期写入的证据"
    assert any(f["path"] == str(target) for f in second.recent_files), (
        "最近文件在两段压缩之后丢失"
    )
    # 目标/约束（用户原话）继续逐字在场——这一半今天就是绿的，用来说明"证据"与"意图"是
    # 两条独立通道，前者坏了不能拿后者顶。
    assert INITIAL_REQUEST in block
    # 摘要本身（模型侧）确实没提这些——所以上面能过，不是摘要记住了，是 CODE 记住了。
    assert str(target) not in second.summary_text
    assert "约束A" not in second.summary_text


def test_trim_after_a_summary_compaction_still_carries_evidence(tmp_path):
    """摘要压缩之后降级成裁剪，早期机械证据也不许断。"""
    target = tmp_path / "report.md"
    target.write_text("x\n", encoding="utf-8")
    messages = _history(target)
    first = build_state(messages, provider=LossySummarizer(), model="offline", keep_tokens=1500)
    assert first is not None
    _grow(messages, start=10, stop=18)
    trimmed = trim_state(messages, prior=first, fraction=0.5)
    assert trimmed is not None and trimmed.trimmed
    assert str(target) in trimmed.working_state
    assert any(f["path"] == str(target) for f in trimmed.recent_files)


# --------------------------------------------------------------------------- #
# 中途改要求：最新更正逐字在出站视图里，旧值不能从旧 checkpoint 复活成"新指令"
# --------------------------------------------------------------------------- #


def test_latest_correction_is_verbatim_after_two_compactions(tmp_path):
    target = tmp_path / "report.md"
    target.write_text("x\n", encoding="utf-8")
    messages = _history(target)
    first = build_state(messages, provider=LossySummarizer(), model="offline", keep_tokens=1500)
    assert first is not None
    _grow(messages, start=10, stop=18)
    # 用户在第二次压缩之后、当前回合之前改了要求
    messages.append({"role": "user", "content": CORRECTION})
    messages.append({"role": "assistant", "content": "按美元重算。"})
    second = build_state(
        messages, provider=LossySummarizer(), model="offline", keep_tokens=1500, prior=first
    )
    assert second is not None

    outbound = apply_to_outbound(messages, second)
    # 最新一条用户消息以**原对象**逐字进入出站视图（既有保护，作为接缝记录）。
    correction = next(m for m in messages if m.get("content") == CORRECTION)
    assert any(m is correction for m in outbound)
    # 旧值（人民币）仍在机械用户列表里作为历史原话，但**不是**最后一条指令；
    # 判定顺序：provider 收到的最后一条 user/assistant 是这条更正之后的内容。
    last_user_index = max(
        i for i, m in enumerate(outbound) if m.get("role") == "user" and m is not outbound[1]
    )
    assert outbound[last_user_index] is correction


# --------------------------------------------------------------------------- #
# save → rebuild：canonical 不动、压缩状态按当前规则重建、机械证据仍在
# --------------------------------------------------------------------------- #


def test_state_round_trips_across_save_and_rebuild(tmp_path):
    from coworker.conversations import ConversationStore
    from coworker.sessions import SessionRecord

    target = tmp_path / "report.md"
    target.write_text("x\n", encoding="utf-8")
    messages = _history(target)
    first = build_state(messages, provider=LossySummarizer(), model="offline", keep_tokens=1500)
    assert first is not None
    _grow(messages, start=10, stop=18)
    second = build_state(
        messages, provider=LossySummarizer(), model="offline", keep_tokens=1500, prior=first
    )
    assert second is not None
    canonical = deepcopy(messages)

    store = ConversationStore(tmp_path / "store")
    try:
        store.save(
            SessionRecord(
                "continuity",
                str(tmp_path),
                "offline",
                "interactive",
                messages=messages,
                compaction=second.as_dict(),
            )
        )
        restored = store.load("continuity")
        assert restored.messages == canonical  # canonical 一字不动
        rebuilt = CompactionState.from_dict(restored.compaction)
        assert rebuilt == second  # 状态按当前规则重建
        out = apply_to_outbound(restored.messages, rebuilt)
        assert str(target) in out[1]["content"]  # 重建后的出站视图仍带机械证据
        assert INITIAL_REQUEST in out[1]["content"]
    finally:
        store.close()


# --------------------------------------------------------------------------- #
# 未知副作用不重跑：三种状态分别取证（未开始 / 执行中结果未知 / 结果已落）
# --------------------------------------------------------------------------- #


def _pending_write(path, call_id="w-pending") -> dict:
    return _call(call_id, "write_file", {"path": str(path), "content": "ok"})


def _executing_notice(call_id="w-pending") -> dict:
    return {
        "role": "notice",
        "kind": "tool_executing",
        "tool_call_id": call_id,
        "tool": "write_file",
        "ts": 1.0,
    }


def test_unknown_side_effect_is_not_rerun_by_resume(tmp_path):
    """执行标记在场、结果未知 ⇒ 恢复只核对不重放；结果已落 ⇒ 无待办。"""
    from coworker.engine import TurnEngine
    from coworker.permissions import PermissionEngine
    from coworker.tools import ToolRegistry

    target = tmp_path / "marker.txt"
    messages = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "写下那份文件"},
        _pending_write(target),
        _executing_notice(),
    ]
    engine = TurnEngine(
        provider=LossySummarizer(),
        registry=ToolRegistry(),
        permissions=PermissionEngine(workspace_root=tmp_path),
        model="offline",
        messages=deepcopy(messages),
    )
    # 未知结果 ⇒ 不列为待执行；执行标记被单独报出，绝不重放。
    assert engine._executing_tool_calls() == [
        ToolCall(id="w-pending", name="write_file", arguments={})
    ]
    assert engine._unanswered_trailing_tool_calls() == []

    # 结果已落（同形状、无待办）⇒ 无未决操作。
    answered = deepcopy(messages[:-1]) + [_result("w-pending", {"ok": True})]
    engine_answered = TurnEngine(
        provider=LossySummarizer(),
        registry=ToolRegistry(),
        permissions=PermissionEngine(workspace_root=tmp_path),
        model="offline",
        messages=answered,
    )
    assert engine_answered._executing_tool_calls() == []
    assert engine_answered._unanswered_trailing_tool_calls() == []

    # 负向对照：无执行标记的未应答调用**会**被列为待办（证明上面的抑制来自标记本身，
    # 不是"恢复一律不干活"）。
    unanswered = deepcopy(messages[:-1])
    engine_pending = TurnEngine(
        provider=LossySummarizer(),
        registry=ToolRegistry(),
        permissions=PermissionEngine(workspace_root=tmp_path),
        model="offline",
        messages=unanswered,
    )
    assert [tc.id for tc in engine_pending._unanswered_trailing_tool_calls()] == ["w-pending"]


# --------------------------------------------------------------------------- #
# 机械通道自身的边界：可逆、可判、有上限、向后兼容旧记录
# --------------------------------------------------------------------------- #


def test_render_and_parse_are_inverses_for_host_receipt_state(tmp_path):
    """宿主收据块逐字可逆；旧形状的保守兼容由执行事实行为控制覆盖。"""
    target = tmp_path / "report.md"
    span = [
        _call("a1", "write_note", {"path": str(target)}),
        _result("a1", {"ok": True}),
        _call("a2", "run_shell", {"command": "wc -l report.md"}),
        _result("a2", {"exit_code": 0}),
        _call("a3", "publish_artifact", {"url": "https://example.invalid/a"}),
        _result("a3", {"ok": True}),
    ]
    rendered = extract_working_state(span)
    assert rendered.startswith("## Working state (from same-batch host receipts)")
    assert f"- {target}" in rendered
    assert "- wc -l report.md  [ok]" in rendered
    assert "- https://example.invalid/a" in rendered
    data = parse_working_state(rendered)
    assert render_working_state(data) == rendered  # 逆运算逐字稳定
    assert parse_working_state("") == {}
    assert parse_working_state("完全不是我们的块") == {}  # 不猜


def test_merge_is_newest_first_deduped_and_bounded():
    prior = {
        "files": ["/old/b.py", "/old/a.py"],
        "commands": ["old-1", "old-2"],
        "artifacts": ["/old/art"],
        "tools": ["write_note"],
    }
    new = {"files": ["/new/c.py", "/old/a.py"], "commands": ["new-1"], "tools": ["run_shell"]}
    merged = merge_working_state(prior, new)
    # 新的一律在前，重复路径只留一次（且以最新位置为准）
    assert merged["files"][:2] == ["/new/c.py", "/old/a.py"]
    assert merged["files"].count("/old/a.py") == 1
    assert merged["commands"] == ["old-1", "old-2", "new-1"]  # 时间序，新的在尾
    assert merged["artifacts"] == ["/old/art"]  # 新 span 没碰，旧的留着
    assert merged["tools"] == ["run_shell", "write_note"]

    # 有上限：长期会话不会越滚越大
    many = merge_working_state(
        {"files": [f"/f{i}" for i in range(50)], "commands": ["c"] * 50},
        {"files": ["/newest"]},
    )
    assert len(many["files"]) == 20 and many["files"][0] == "/newest"
    assert len(many["commands"]) == 10


def test_a_state_persisted_before_carry_forward_still_hands_its_evidence_on(tmp_path):
    """修前落盘的记录只有文本：下一次压缩必须把它并进来，而不是丢掉。"""
    target = tmp_path / "early.md"
    legacy = CompactionState(
        boundary_index=6,
        summary_text="old summary",
        working_state=render_working_state({"files": [str(target)], "tools": ["write_note"]}),
        user_messages=[INITIAL_REQUEST],
    )
    # 旧记录解析得回来（向后兼容的唯一依据就是我们自己的渲染格式）
    assert parse_working_state(legacy.working_state)["files"] == [str(target)]

    messages = [{"role": "system", "content": "sys"}]
    messages += _filler(range(10))
    current = build_state(messages, provider=LossySummarizer(), model="offline",
                          keep_tokens=1500, prior=legacy)
    assert current is not None
    assert str(target) in current.working_state
    assert INITIAL_REQUEST in current.user_messages


def test_carried_recent_files_are_refreshed_not_remembered(tmp_path):
    """被携带的文件路径要重新看盘：删掉了就标 missing，不许拿旧摘录当现状。"""
    gone = tmp_path / "gone.md"
    kept = tmp_path / "kept.md"
    kept.write_text("still here\n", encoding="utf-8")
    prior = [
        {"path": str(gone), "exists": True, "head": "很久以前的内容", "accessed": True},
        {"path": str(kept), "exists": True, "head": "old head", "accessed": True},
    ]
    span = [_call("n1", "write_note", {"path": str(tmp_path / "fresh.md")}),
            _result("n1", {"ok": True})]
    merged = merge_recent_files(prior, span)
    assert [f["path"] for f in merged] == [str(tmp_path / "fresh.md"), str(gone), str(kept)]
    assert merged[1]["exists"] is False and merged[1]["head"] == ""
    assert merged[2]["head"].startswith("still here")  # 重新读的，不是旧摘录
    assert len(merge_recent_files(prior, span, limit=2)) == 2


# --------------------------------------------------------------------------- #
# 整段旅程（真实 SessionManager）：改要求 → 两次压缩 → 中途停止保存 → 重建恢复
# --------------------------------------------------------------------------- #


class ContinuityProvider(ProviderClient):
    """主对话脚本：第一次调用写一份证据文件，之后按用户可见的节奏回长文本；
    摘要调用回**有损摘要**，所以出站块里任何存活的东西都必须是机械通道给的。"""

    def __init__(self, report_path) -> None:
        self.report_path = report_path
        self.main_calls: list[list[dict]] = []
        self.summary_calls = 0
        self.pending: ToolCall | None = None
        self._first = True

    def complete(self, *, model, messages, tools=None, **settings):
        if messages and "compacting an AI coworker" in str(messages[0].get("content", "")):
            self.summary_calls += 1
            return AssistantTurn(text=LOSSY_SUMMARY, finish_reason="stop")
        self.main_calls.append([dict(m) for m in messages])
        if self._first:
            self._first = False
            return AssistantTurn(
                tool_calls=[ToolCall(id="ev-1", name="write_note",
                                     arguments={"path": str(self.report_path)})],
                finish_reason="tool_calls",
            )
        if self.pending is not None:
            call, self.pending = self.pending, None
            return AssistantTurn(tool_calls=[call], finish_reason="tool_calls")
        prompt_tokens = sum(len(json.dumps(m, default=str)) for m in messages) // 4
        return AssistantTurn(
            # 930（outbound_history_930）：压缩触发阈值现在必须留得下"给历史正文"的一份余量
            # （会话实测固定开销的 2×），每轮体量相应放大，场景才能在有限轮数里压到两次。
            text="turn: " + "y" * 12_000,
            finish_reason="stop",
            usage=TokenUsage(input=prompt_tokens, output=120),
        )

    def capabilities(self, model):
        return ModelCapabilities()


def test_real_session_continuity_through_two_compactions_stop_and_rebuild(tmp_path):
    from coworker.tools.schema import ToolMetadata

    from coworker.server.manager import SessionManager

    report = tmp_path / "report.md"
    runs = {"note": 0}
    provider = ContinuityProvider(report)
    manager = SessionManager(workspace=tmp_path, provider=provider)
    sid = "continuity-e2e"

    def write_note(path: str) -> dict:
        runs["note"] += 1
        Path(path).write_text("amount,currency\n1.00,USD\n", encoding="utf-8")
        return {"ok": True, "chars": 27}

    async def drain(engine, text: str) -> None:
        async for _ in engine.run(text):
            pass

    async def scenario():
        engine = manager.get_engine(sid, agent="cowork", workspace=str(tmp_path))
        engine.registry.register(
            write_note,
            metadata=ToolMetadata(category="search", risk_level="low", requires_approval=False),
        )
        # 与既有 smoke 同一种做法：直接把窗口调小（走真实 Settings 读取路径），
        # 不为测试新增任何配置入口。**930（outbound_history_930）**：触发阈值必须留得下
        # "给历史正文"的一份余量（`compaction.trigger_leaves_work_room`）——原来硬写的
        # 3,000 < 本会话固定开销（工具表＋系统提示）＝"工具表刚装好就过阈值"，正是那条判据
        # 拦的形状；这里按**本会话实测的固定开销**取 2×（判据边界值），场景照旧压到两次。
        manager._prefs["compaction_cap_tokens"] = 2 * engine._static_overhead_tokens()
        # ① 目标 + 两条约束 + 输入来源；第一次工具调用留下机械证据。
        await drain(engine, INITIAL_REQUEST)
        assert report.exists() and runs["note"] == 1

        # ② 长输出跨过两次真实压缩（上限 14 轮，够到就停，测量值不用写死）。
        for i in range(14):
            await drain(engine, f"继续第 {i} 步")
            if sum(1 for m in engine.messages if m.get("kind") == "compacted") >= 2:
                break
        compacted = sum(1 for m in engine.messages if m.get("kind") == "compacted")
        assert compacted >= 2, f"只压了 {compacted} 次，场景没成立"
        assert engine.compaction_state is not None

        # ③ 中途改要求。
        await drain(engine, CORRECTION)

        # ③.5 等到一次**发生在更正之后**的压缩（上限 6 轮）。改前 cap 小到"每轮都压"，
        # 更正那一轮之后必然再压一次；**930** 起 cap 必须留得下工作余量 ⇒ 压缩不再每轮发生，
        # 所以显式等到压缩边界越过更正那条消息——这测的才是"更正不被自己的摘要吃掉"。
        correction_index = next(
            index for index, message in enumerate(engine.messages)
            if message.get("role") == "user" and CORRECTION in str(message.get("content", ""))
        )
        for i in range(6):
            state = engine.compaction_state
            if state is not None and state.boundary_index > correction_index:
                break
            await drain(engine, f"继续整理第 {i} 段")
        assert engine.compaction_state is not None
        assert engine.compaction_state.boundary_index > correction_index, "更正之后没有发生压缩，场景没成立"

        # ④ 中途停止：模型问了问题（未决操作），回合挂起 → 保存 → 重建。
        provider.pending = ToolCall(id="q-1", name="ask_user",
                                    arguments={"question": "报告要以什么口径截止？",
                                               "options": ["上月", "上季度"]})
        task = asyncio.create_task(drain(engine, "继续"))
        pending = []
        for _ in range(200):
            await asyncio.sleep(0.02)
            pending = manager.inbox.pending(sid)
            if pending:
                break
        assert pending and pending[0].kind == "question", "未决操作没有挂起"
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        manager.save(sid, engine)
        boundary_saved = engine.compaction_state.boundary_index
        manager._engines.pop(sid, None)

        rebuilt = manager.get_engine(sid, agent="cowork", workspace=str(tmp_path))
        assert rebuilt.compaction_state is not None
        assert rebuilt.compaction_state.boundary_index == boundary_saved
        assert boundary_saved >= 2  # 至少压了两段（场景前提，不是断言实现细节）

        # 出站视图（= provider 真正收到的东西）仍然带着目标、约束和机械证据。
        block = rebuilt._outbound_messages()[1]["content"]
        assert INITIAL_REQUEST in block, "约束在第二次压缩之后丢了"
        assert str(report) in block, "机械证据在第二次压缩之后丢了"
        # 最新更正逐字仍在出站视图里（没被自己的摘要吃掉）。
        assert CORRECTION in block
        assert any(
            m.get("role") == "user" and CORRECTION in str(m.get("content"))
            for m in rebuilt._outbound_messages()
        )
        # 未决操作仍在；且没有任何副作用被重放。
        assert [tc.id for tc in rebuilt._unanswered_trailing_tool_calls()] == ["q-1"]
        assert runs["note"] == 1 and provider.summary_calls >= 2

        # ⑤ 回答之后恢复：完成本回合，副作用仍然只有一次。
        await manager.resolve_inbox(pending[0].id, "上季度")
        assert runs["note"] == 1
        assert manager.inbox.pending(sid) == []
        answered = [
            m for m in manager.session_store.load(sid).messages
            if m.get("role") == "tool" and m.get("tool_call_id") == "q-1"
        ]
        assert answered and json.loads(str(answered[0].get("content")))["answer"] == "上季度"

    asyncio.run(scenario())
