"""930 交付完整性（J2 归因 §7-1／§7-2）：出站上下文自证 ＋ 跨工具重复签名早停。

**这两条补的是同一个缺口的两面**（证据：`docs/evidence/j2-attribution-930/README.md`）：

* §7-1 **出站上下文计量核对**：真 usage vs 压缩/装配后的实际出站消息估算，越线写一条
  审计 ＋ 会话提示。不是拿 canonical 全历史作分母，不证明05历史丢失。
  **只增观测**：出站内容一个字节不动。
* §7-2 **跨工具重复签名早停**：现有 `no_progress_same_tool` 只数**连续同一工具**；
  05 那趟三个材料的读签名重复 36／34／31 次、而**最长连续只有 7 次** ⇒ 定义性看不见。
  新计数按 `(工具, sha1(参数))` 走：**换工具不清零**，**同样的调用 + 同样的返回**才算一次
  （合法轮询不被误停），**一次成功写入把整张表清空**。

**四个正向控制**：① 交替重读被停（口径见下）；② 合法轮询（返回在变）不被误停；
③ 期间有成功写入 ⇒ 清零；④ 小会话/对得上的 usage 不报。
**负向对照（改前红）**：`test_negative_before_the_guard_the_interleaved_burn_runs_to_the_ceiling`
把阈值挂成极大 ⇒ 复现改前的形状（交替重读一路烧到回合上限、一条停手都没有）。
"""

from __future__ import annotations

import asyncio
import json

import pytest

from coworker import compaction as compaction_module
from coworker import engine as engine_module
from coworker.engine import (
    ATTEMPT_ROUNDS_CODE,
    CONTEXT_FEED_MIN_RATIO,
    NO_PROGRESS_CODE,
    NO_PROGRESS_LIMIT,
    REPEATED_CALL_CODE,
    REPEATED_CALL_LIMIT,
    REPEATED_FAILURE_CODE,
    RETRIABLE_STOP_KINDS,
    TurnEngine,
)
from coworker.events import EventType
from coworker.permissions import Mode, PermissionEngine
from coworker.providers import AssistantTurn, ModelCapabilities, ProviderClient, ToolCall
from coworker.providers.base import TokenUsage
from coworker.tools import ToolRegistry


class _ScriptProvider(ProviderClient):
    """按序循环发工具调用；跑到 `stop_after` 就改说一句话收尾（可选每次上报 usage）。"""

    def __init__(self, calls, *, final_usage=None, usage_every_call=None, stop_after=None):
        self.calls = list(calls)
        self.served = 0
        self.stop_after = stop_after
        self.final_usage = final_usage
        self.usage_every_call = usage_every_call
        self.model_calls = 0

    def complete(self, *, model, messages, tools=None, **settings):
        self.model_calls += 1
        done = (not self.calls
                or (self.stop_after is not None and self.served >= self.stop_after))
        if done:
            return AssistantTurn(text="done", finish_reason="stop",
                                 usage=self.final_usage)
        name, args = self.calls[self.served % len(self.calls)]
        self.served += 1
        return AssistantTurn(
            tool_calls=[ToolCall(f"c{self.served}", name, args)],
            finish_reason="tool_calls",
            usage=self.usage_every_call,
        )

    def capabilities(self, model):
        return ModelCapabilities()


def _engine(tmp_path, calls, *, results=None, max_iterations=30, provider=None,
            stop_after=None, turn_limits=None):
    registry = ToolRegistry()
    executed: list[str] = []
    results = results or {}

    def make(name, default):
        def tool(**kwargs):
            executed.append(name)
            value = results.get(name, default)
            return value() if callable(value) else value

        tool.__name__ = name
        registry.register(
            tool,
            schema={"type": "function", "function": {"name": name, "parameters": {
                "type": "object", "properties": {"command": {"type": "string"},
                                                 "path": {"type": "string"},
                                                 "content": {"type": "string"}},
            }}},
        )

    for name, default in (
        ("run_shell", {"exit_code": 0, "output": "ok"}),
        ("list_files", {"path": "materials", "entries": ["detail.csv", "policy.md"]}),
        ("read_file", {"content": "the same material, byte for byte"}),
        ("write_file", "written"),
    ):
        make(name, default)
    eng = TurnEngine(
        provider=provider or _ScriptProvider(calls, stop_after=stop_after),
        registry=registry,
        permissions=PermissionEngine(workspace_root=tmp_path, mode=Mode.AUTO),
        model="fake",
        max_iterations=max_iterations,
        turn_limits=turn_limits,
    )
    return eng, executed


def _run(eng, prompt="go"):
    async def scenario():
        return [event async for event in eng.run(prompt)]

    return asyncio.run(scenario())


def _turn_end(events):
    return [e for e in events if e.type is EventType.TURN_END][-1].data


def _interleaved_burn(n=30):
    """05 的形状：读同一个材料，中间夹一次 `list_files`（把"连续同一工具"打断）。"""
    calls = []
    for _ in range(n):
        calls.append(("read_file", {"path": "materials/detail.csv"}))
        calls.append(("list_files", {"path": "materials"}))
    return calls


# ── P0-1 跨工具重复签名早停 ────────────────────────────────────────────────────


def test_interleaved_repeat_reads_are_stopped_at_the_limit(tmp_path):
    """**正向 ①**：同一个读签名**非连续**地重复到上限 ⇒ 停手（改前：一路烧到回合上限）。"""
    eng, executed = _engine(tmp_path, _interleaved_burn(30), max_iterations=30)
    audits: list[dict] = []
    eng.audit_sink = audits.append
    events = _run(eng)

    # 读／列交替：第 6 次读 = 第 11 条调用 ⇒ 停在第 11 条（不是第 30 个模型回合）。
    assert len(executed) == REPEATED_CALL_LIMIT * 2 - 1, executed
    end = _turn_end(events)
    assert end["status"] == REPEATED_CALL_CODE
    assert end["count"] == REPEATED_CALL_LIMIT
    assert end["tool"] == "read_file"
    rows = [r for r in audits if r.get("stage") == "no_progress_repeated_call"]
    assert len(rows) == 1
    assert rows[0]["reason"] == REPEATED_CALL_CODE
    payload = json.loads(rows[0]["result_preview"])
    assert payload["count"] == REPEATED_CALL_LIMIT
    assert "detail.csv" not in rows[0]["result_preview"]      # 审计里只有指纹，没有正文
    # 停手仍进"停下来问人"那一族（表尾可续 ⇒ 用户"继续"能再给一整轮预算）。
    assert [m.get("kind") for m in eng.messages
            if m.get("role") == "notice"] == ["no_progress"]
    assert "no_progress" in RETRIABLE_STOP_KINDS


def test_the_existing_consecutive_guard_never_sees_this_shape():
    """**改前的盲区**：这条形状里"最长连续同一工具"=1，远在 `NO_PROGRESS_LIMIT` 之下。"""
    longest = run = 0
    previous = ""
    for name, _ in _interleaved_burn(40):
        run = run + 1 if name == previous else 1
        previous = name
        longest = max(longest, run)
    assert longest == 1
    assert longest < NO_PROGRESS_LIMIT


def test_positive_control_a_polling_a_changing_file_is_never_stopped(tmp_path):
    """**正向 ②**（合法轮询）：同一个读调用、但**每次拿回来的内容在变** ⇒ 不许被误停。"""
    counter = {"n": 0}

    def changing(**kwargs):
        counter["n"] += 1
        return {"path": kwargs.get("path"), "content": f"line {counter['n']}"}

    def changing_list(**kwargs):
        counter["n"] += 1
        return {"path": kwargs.get("path"), "entries": [f"entry-{counter['n']}"]}

    eng, executed = _engine(tmp_path, _interleaved_burn(30),
                            results={"read_file": changing, "list_files": changing_list},
                            max_iterations=30)
    audits: list[dict] = []
    eng.audit_sink = audits.append
    events = _run(eng)
    assert len(executed) == 30, len(executed)        # 30 个回合跑满，一条都没被切
    assert _turn_end(events)["status"] == "max_iterations_exceeded"
    assert not [r for r in audits if r.get("stage") == "no_progress_repeated_call"]


def _pending_poll_snapshot(*, state="running"):
    return {"task_id": "bg-1", "status": state,
            "exit_code": None if state == "running" else 0,
            "output": "", "output_complete": False, "truncated": False}


def _shell_poll_engine(tmp_path, snapshot, *, polls=25, interleaved=False,
                       turn_limits=None, on_poll=None):
    """真实后台回执形状，执行器留在内存；不启动 shell/后台任务。"""
    calls = []
    for _ in range(polls):
        calls.append(("shell_task_output", {"task_id": "bg-1"}))
        if interleaved:
            calls.append(("current_time", {}))
    eng, executed = _engine(tmp_path, calls, max_iterations=100,
                            stop_after=len(calls), turn_limits=turn_limits)

    def shell_task_output(task_id):
        executed.append("shell_task_output")
        if on_poll is not None:
            on_poll()
        return dict(snapshot)

    def current_time():
        executed.append("current_time")
        return {"tick": len(executed)}

    for fn, properties in (
        (shell_task_output, {"task_id": {"type": "string"}}),
        (current_time, {}),
    ):
        eng.registry.register(fn, schema={"type": "function", "function": {
            "name": fn.__name__, "parameters": {
                "type": "object", "properties": properties,
            },
        }})
    return eng, executed


@pytest.mark.parametrize("state", ["running", "draining"])
@pytest.mark.parametrize("interleaved", [False, True])
def test_quiet_background_polling_is_waiting_not_repeated_work(tmp_path, state, interleaved):
    """静默运行/收尾可以超过6次，连续等待可超过旧20次；仍不超总尝试预算。"""
    polls = 12 if interleaved else 25
    eng, executed = _shell_poll_engine(tmp_path, _pending_poll_snapshot(state=state),
                                       polls=polls, interleaved=interleaved)
    events = _run(eng)
    assert _turn_end(events)["status"] == "completed"
    assert executed.count("shell_task_output") == polls
    assert eng.stop_reason is None


def test_quiet_background_polling_keeps_the_step_limit(tmp_path):
    eng, executed = _shell_poll_engine(tmp_path, _pending_poll_snapshot(),
                                       turn_limits={"step_limit": 10})
    events = _run(eng)
    assert _turn_end(events)["stop_code"] == "step_limit_exceeded"
    assert executed.count("shell_task_output") == 10


def test_quiet_background_polling_keeps_the_wall_time_limit(tmp_path):
    clock = [0.0]
    eng, executed = _shell_poll_engine(
        tmp_path, _pending_poll_snapshot(), turn_limits={"wall_seconds": 10},
        on_poll=lambda: clock.__setitem__(0, clock[0] + 1),
    )
    eng._budget.clock = lambda: clock[0]
    events = _run(eng)
    assert _turn_end(events)["stop_code"] == "wall_time_exceeded"
    assert executed.count("shell_task_output") == 10


def test_quiet_background_polling_keeps_the_iteration_limit(tmp_path):
    eng, executed = _shell_poll_engine(tmp_path, _pending_poll_snapshot())
    eng.max_iterations = 10
    assert _turn_end(_run(eng))["status"] == "max_iterations_exceeded"
    assert executed.count("shell_task_output") == 10


def test_quiet_background_polling_keeps_the_attempt_round_cap(tmp_path):
    eng, executed = _shell_poll_engine(tmp_path, _pending_poll_snapshot(), interleaved=True)
    assert _turn_end(_run(eng))["status"] == ATTEMPT_ROUNDS_CODE
    assert executed.count("shell_task_output") == 20


@pytest.mark.parametrize("snapshot", [
    {"error": "unknown task: bg-1"},
    {**_pending_poll_snapshot(), "error": "output capture failed"},
    {**_pending_poll_snapshot(), "status": "error"},
    {**_pending_poll_snapshot(), "status": "exited", "exit_code": 0,
     "output_complete": True},
    {**_pending_poll_snapshot(state="draining"), "exit_code": 7},
    {**_pending_poll_snapshot(), "task_id": "bg-other"},
    {**_pending_poll_snapshot(), "exit_code": 0},
    {**_pending_poll_snapshot(), "output_complete": True},
    {**_pending_poll_snapshot(), "refused": True},
])
def test_non_pending_background_results_still_stop_repetition(tmp_path, snapshot):
    """工具名不免检：异常、未知、结束与不一致快照仍受重复守则约束。"""
    eng, executed = _shell_poll_engine(tmp_path, snapshot, interleaved=True)
    events = _run(eng)
    end = _turn_end(events)
    assert end["status"] == REPEATED_CALL_CODE
    assert end["tool"] == "shell_task_output"
    assert executed.count("shell_task_output") == REPEATED_CALL_LIMIT


def test_waiting_does_not_clear_unrelated_repeated_reads(tmp_path):
    eng, _ = _shell_poll_engine(tmp_path, _pending_poll_snapshot())
    calls = []
    for _ in range(10):
        calls.append(("read_file", {"path": "same-material"}))
        calls.append(("shell_task_output", {"task_id": "bg-1"}))
    eng.provider = _ScriptProvider(calls)
    end = _turn_end(_run(eng))
    assert end["status"] == REPEATED_CALL_CODE
    assert end["tool"] == "read_file"
    assert end["count"] == REPEATED_CALL_LIMIT


@pytest.mark.parametrize("status", ["error", "refused", "interrupted"])
def test_non_ok_tool_status_is_not_pending_waiting(tmp_path, status):
    eng, _ = _shell_poll_engine(tmp_path, _pending_poll_snapshot())
    for index in range(REPEATED_CALL_LIMIT):
        eng._record_result(ToolCall(f"p{index}", "shell_task_output", {"task_id": "bg-1"}),
                           _pending_poll_snapshot(), status)
    assert eng.stop_reason[0] == REPEATED_CALL_CODE


def test_positive_control_a_successful_write_clears_the_count(tmp_path):
    """**正向 ③**：同样的重复读，但**中间有成功写入**（推进）⇒ 计数清零、不许停。"""
    calls = []
    for round_ in range(8):
        calls.extend(_interleaved_burn(1))
        if round_ in (3, 6):
            calls.append(("write_file", {"path": f"notes-{round_}.md", "content": "progress"}))
    eng, executed = _engine(tmp_path, calls, max_iterations=30, stop_after=len(calls))
    audits: list[dict] = []
    eng.audit_sink = audits.append
    events = _run(eng)
    # 8 轮 × 2 条 + 2 次写入 = 18 条；同一个读签名出现 8 次（> 阈值 6），但每次都插着推进。
    assert len(executed) == 18, executed
    assert _turn_end(events)["status"] == "completed"
    assert not [r for r in audits if r.get("stage") == "no_progress_repeated_call"]


def test_negative_before_the_guard_the_interleaved_burn_runs_to_the_ceiling(tmp_path, monkeypatch):
    """**负向（改前红）**：把这条早停挂成"不生效" ⇒ 复现改前形状：30 个回合烧完、0 条停手。"""
    monkeypatch.setattr(engine_module, "REPEATED_CALL_LIMIT", 10 ** 9)
    eng, executed = _engine(tmp_path, _interleaved_burn(30), max_iterations=30)
    audits: list[dict] = []
    eng.audit_sink = audits.append
    events = _run(eng)
    assert len(executed) == 30, len(executed)
    assert _turn_end(events)["status"] == "max_iterations_exceeded"
    assert not [r for r in audits
                if r.get("stage") in ("no_progress_repeated_call", "no_progress_stop")]


def test_a_failed_call_with_changing_results_is_not_a_repeat(tmp_path, monkeypatch):
    """边界：调用失败、但**每次返回不同** ⇒ 不算"同一个调用重复"（返回指纹在变）。"""
    counter = {"n": 0}

    def flaky(**kwargs):
        counter["n"] += 1
        return {"error": f"transient {counter['n']}"}

    def moving_list(**kwargs):
        counter["n"] += 1
        return {"path": kwargs.get("path"), "entries": [f"e{counter['n']}"]}

    # 隔离第 58 回合那条（同目标连续失败，阈值 3）：这里要单看"返回在变 ⇒ 不算重复"。
    monkeypatch.setattr(engine_module, "REPEATED_FAILURE_LIMIT", 10 ** 9)
    eng, executed = _engine(tmp_path, _interleaved_burn(30),
                            results={"read_file": flaky, "list_files": moving_list},
                            max_iterations=30)
    events = _run(eng)
    assert len(executed) == 30, len(executed)
    assert _turn_end(events)["status"] == "max_iterations_exceeded"


def test_the_repeat_count_lifecycle_is_one_turn(tmp_path):
    """生命周期＝这一轮：同一个调用连跑两轮 ⇒ **每轮各自数到 3**（不是累积到 6 才停）。"""
    calls = [("read_file", {"path": "same"})]
    eng, executed = _engine(tmp_path, calls, max_iterations=3)
    for expected, prompt in ((3, "go"), (3, "again")):
        events = _run(eng, prompt)
        assert _turn_end(events)["status"] == "max_iterations_exceeded"
        counts = [count for count, _ in eng.repeat_calls.values()]
        assert counts == [expected], (prompt, eng.repeat_calls)
    assert len(executed) == 6          # 两个回合各 3 次（同一个签名）——没有累积成 6 才停


def test_the_four_stops_are_separate_codes():
    """四条停手**并列、不合并**（58／59／60／930 各自己的稳定 code）。"""
    assert len({REPEATED_FAILURE_CODE, NO_PROGRESS_CODE, ATTEMPT_ROUNDS_CODE,
                REPEATED_CALL_CODE}) == 4
    assert REPEATED_CALL_CODE == "no_progress_repeated_call"
    assert REPEATED_CALL_LIMIT == 6
    assert CONTEXT_FEED_MIN_RATIO == 0.5


def test_bench_classifies_the_new_stop_as_our_own_cap():
    """**消费面**：新 code 必须仍被 bench 记成 `stopped_by_cap`（不许混进 `model_or_tool_error`）。

    两路都钉：① 按 code（`run_ours.STOP_CODES` 已登记）；② 按人话（那句以「我用 」开头 ⇒
    老产物/无 reason 的兜底路径也认得它）。
    """
    import importlib.util
    from pathlib import Path

    bench = Path(__file__).resolve().parents[2] / "bench" / "harness-parity" / "run_ours.py"
    spec = importlib.util.spec_from_file_location("j2_run_ours", bench)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert REPEATED_CALL_CODE in module.STOP_CODES
    assert module.classify_error(REPEATED_CALL_CODE, "")[0] == "stopped_by_cap"
    sentence = (
        f"我用 read_file 把同一个调用重复了 {REPEATED_CALL_LIMIT} 次（参数一样、拿回来的也一样）、"
        f"这一轮没有前进：先停下，把卡点查清再继续。"
    )
    assert module.classify_error("", sentence)[0] == "stopped_by_cap"


# ── P0-2 出站上下文自证 ────────────────────────────────────────────────────────


def _mismatched_provider(*, real_prompt_tokens=120, calls=None, every_call=False):
    usage = TokenUsage(input=real_prompt_tokens, output=5)
    calls = calls if calls is not None else [("read_file", {"path": f"f{i}"}) for i in range(3)]
    return _ScriptProvider(
        calls,
        final_usage=usage,
        usage_every_call=usage if every_call else None,
        stop_after=len(calls),
    )


def _mismatched_engine(tmp_path, *, real_prompt_tokens=120, max_iterations=10, every_call=False):
    bulk = "x" * 40_000                   # ≈10 k token 的历史：我们以为已经发出去
    eng, _ = _engine(
        tmp_path, [],
        results={"read_file": {"path": "f", "content": bulk}},
        max_iterations=max_iterations,
        provider=_mismatched_provider(real_prompt_tokens=real_prompt_tokens,
                                      every_call=every_call),
    )
    return eng


def test_a_prompt_much_smaller_than_our_estimate_is_recorded_and_told(tmp_path):
    """**正向 ①**：真 usage 远小于我们的估算 ⇒ 一条审计 ＋ 一行会话提示，**出站内容不变**。"""
    eng = _mismatched_engine(tmp_path)
    audits: list[dict] = []
    eng.audit_sink = audits.append
    events = _run(eng)
    assert _turn_end(events)["status"] == "completed"

    rows = [r for r in audits if r.get("stage") == "context_feed_mismatch"]
    assert len(rows) == 1
    assert rows[0]["status"] == "warn"
    assert "real_prompt_tokens=120" in rows[0]["reason"]
    assert "ratio=" in rows[0]["reason"] and "outbound_messages=" in rows[0]["reason"]
    notices = [m for m in eng.messages
               if m.get("role") == "notice" and m.get("kind") == "context_feed_mismatch"]
    assert len(notices) == 1
    assert "两种计量差距较大" in notices[0]["text"]
    assert "出站消息估算" in notices[0]["text"]
    assert "完整历史" not in notices[0]["text"]
    # **不改出站**：notice 整条不进 provider feed（role="notice" 被丢掉）。
    outbound = eng._outbound_messages()
    assert all(m.get("role") != "notice" for m in outbound)
    assert "两种计量差距较大" not in json.dumps(outbound, ensure_ascii=False)


def test_the_mismatch_is_reported_once_per_turn(tmp_path):
    """不刷屏（① 同一轮只报一次）：一轮里有**多次**越线的模型调用 ⇒ 仍只有一条。"""
    eng = _mismatched_engine(tmp_path, max_iterations=10, every_call=True)
    audits: list[dict] = []
    eng.audit_sink = audits.append
    _run(eng)
    assert eng.provider.model_calls >= 4             # 确实越线了好几次
    assert len([r for r in audits if r.get("stage") == "context_feed_mismatch"]) == 1
    assert len([m for m in eng.messages
                if m.get("kind") == "context_feed_mismatch"]) == 1


def test_the_mismatch_is_deduplicated_by_shape(tmp_path):
    """不刷屏（② 相同形状去重）：同一形状第二次越线 ⇒ 不再写第二条。"""
    eng = _mismatched_engine(tmp_path)
    audits: list[dict] = []
    eng.audit_sink = audits.append
    eng.messages.append({"role": "user", "content": "x" * 40_000})
    eng._note_context_feed(120)
    rows = [r for r in audits if r.get("stage") == "context_feed_mismatch"]
    assert len(rows) == 1
    # 模拟"下一轮又撞上同一形状"：只有"同一轮"那道闸门被清，形状表（跨轮）还在。
    eng._context_feed_reported = False
    eng._note_context_feed(120)
    assert len([r for r in audits if r.get("stage") == "context_feed_mismatch"]) == 1
    # 对照：形状真的变了（出站条数变了）⇒ 允许再报一条（去重不是"永久闭嘴"）。
    eng._context_feed_reported = False
    eng.messages.append({"role": "user", "content": "one more turn"})
    eng._note_context_feed(120)
    assert len([r for r in audits if r.get("stage") == "context_feed_mismatch"]) == 2


def test_a_matching_prompt_is_never_reported(tmp_path, monkeypatch):
    """**负向 ①**：真 usage 与我们以为发出去的那份对得上 ⇒ 一条都不报。"""
    eng = _mismatched_engine(tmp_path)
    # Above the estimate floor: actually exercise the matching-ratio branch.
    monkeypatch.setattr(compaction_module, "estimate_tokens", lambda messages: 10_000)
    monkeypatch.setattr(engine_module._compaction, "estimate_tokens", lambda messages: 10_000)
    eng.provider.final_usage = TokenUsage(input=10_000, output=5)
    audits: list[dict] = []
    eng.audit_sink = audits.append
    _run(eng)
    assert not [r for r in audits if r.get("stage") == "context_feed_mismatch"]
    assert not [m for m in eng.messages if m.get("kind") == "context_feed_mismatch"]


def test_context_metering_compares_compacted_outbound_not_full_history(tmp_path):
    """正常压缩后的原文差额不是请求链路丢失；只比较实际出站快照。"""
    eng = _mismatched_engine(tmp_path)
    eng.messages = [
        {"role": "system", "content": "instructions"},
        {"role": "user", "content": "earlier request"},
        {"role": "assistant", "content": "x" * 400_000},
        {"role": "user", "content": "continue"},
        {"role": "assistant", "content": "current work"},
    ]
    eng.compaction_state = compaction_module.CompactionState(
        boundary_index=3, summary_text="summary " * 2_000, working_state="",
    )
    eng._last_outbound_messages = eng._outbound_messages()
    estimate = compaction_module.estimate_tokens(eng._last_outbound_messages)
    assert estimate >= engine_module.CONTEXT_FEED_MIN_ESTIMATE_TOKENS
    assert compaction_module.estimate_tokens(eng.messages) > 20 * estimate
    audits = []
    eng.audit_sink = audits.append
    eng._note_context_feed(estimate)
    assert not audits
    assert not [m for m in eng.messages if m.get("kind") == "context_feed_mismatch"]
    eng._note_context_feed(estimate // 4)
    assert [row["stage"] for row in audits] == ["context_feed_mismatch"]


def test_a_small_session_is_not_judged(tmp_path):
    """**负向 ②**（小会话不判）：估算低于地板 ⇒ 比例再离谱也不报。"""
    provider = _ScriptProvider([("read_file", {"path": "tiny"})],
                               final_usage=TokenUsage(input=1, output=1))
    eng, _ = _engine(tmp_path, [], results={"read_file": "hi"}, max_iterations=3,
                     provider=provider)
    audits: list[dict] = []
    eng.audit_sink = audits.append
    _run(eng)
    assert not [r for r in audits if r.get("stage") == "context_feed_mismatch"]
    assert not [m for m in eng.messages if m.get("kind") == "context_feed_mismatch"]
